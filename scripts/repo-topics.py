#!/usr/bin/env python3
"""按声明同步 GitHub 仓库的 topics。

为什么要有这个脚本：`PUT /repos/{owner}/{repo}/topics` 是**整体覆盖**语义——
请求体就是最终的完整集合，没写进去的会被删掉。手工 `gh api -X PUT` 时只要漏抄
一项就会静默丢 topic，而且没人会发现。这里把「读回现值 → 算差异 → 整体写回」
固定成一条命令，并把列表本身也做成声明式的。

声明文件是仓库根的 `.github/topics.json`：

    {
      "topics": ["docker", "oci", "container-images"],     # 固定部分（角色类）
      "derive": ["scripts/buildplan/specs/*.py"],          # 可选：按文件名派生
      "derive_dockerfiles": ["Dockerfile.*"]               # 可选：Dockerfile.<名> 取后缀
    }

派生出来的名字和 `topics` 取并集（去重、保持顺序：先固定后派生）。这样新增一个
发行版 / 派生变体时，只要 spec 文件落地，topic 就自动跟上，不用回来改列表——这是
本脚本存在的第二个理由。

用法：

    # 只看差异（默认，不改远端）；有差异时退出码 3
    python3 scripts/repo-topics.py

    # 真的写回
    python3 scripts/repo-topics.py --apply

    # 连「未声明但远端存在」的 topic 一起删（默认保留，避免误删手工加的）
    python3 scripts/repo-topics.py --prune --apply

    # 同步别的仓库（CI 里三个仓库各 checkout 到不同目录后逐个跑）
    python3 scripts/repo-topics.py --repo yingquelou/wsl-images \\
        --decl ../repos/wsl-images/.github/topics.json --apply

凭据：优先用环境变量 GH_TOKEN / GITHUB_TOKEN，没有则退回 `gh auth token`。
写 topics 需要带 `repo` 权限的 PAT；Actions 内置的 GITHUB_TOKEN 没有
Administration 权限，会返回 404。
"""

import argparse
import glob
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"
TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
MAX_TOPICS = 20
MAX_LEN = 50


def die(msg, code=2):
    print("repo-topics: " + msg, file=sys.stderr)
    sys.exit(code)


def load_decl(path):
    if not os.path.isfile(path):
        die("声明文件不存在：%s" % path)
    try:
        cfg = json.load(open(path, encoding="utf-8"))
    except ValueError as exc:
        die("声明文件不是合法 JSON：%s（%s）" % (path, exc))
    if not isinstance(cfg, dict):
        die("声明文件顶层必须是对象：%s" % path)
    for key in ("topics", "derive", "derive_dockerfiles"):
        val = cfg.get(key, [])
        if not isinstance(val, list) or any(not isinstance(x, str) for x in val):
            die("%s 的 %s 必须是字符串数组" % (path, key))
    return cfg


def derive_names(decl_path, cfg):
    """从 spec 目录 / Dockerfile 名派生 topic，路径相对声明文件所属仓库根。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(decl_path)))
    names = []
    for pattern in cfg.get("derive", []):
        for path in sorted(glob.glob(os.path.join(root, pattern))):
            stem = os.path.splitext(os.path.basename(path))[0]
            if stem.startswith("_"):        # __init__ 之类的内部模块不算产出
                continue
            names.append(stem.lower())
    for pattern in cfg.get("derive_dockerfiles", []):
        for path in sorted(glob.glob(os.path.join(root, pattern))):
            base = os.path.basename(path)
            if "." not in base:
                continue
            # Dockerfile.alpine -> alpine（只取第一个后缀，避免 Dockerfile.foo.bak 这类噪声）
            names.append(base.split(".", 1)[1].lower())
    return names


def desired_topics(decl_path, cfg):
    ordered = []
    for name in list(cfg.get("topics", [])) + derive_names(decl_path, cfg):
        name = name.strip().lower()
        if name and name not in ordered:
            ordered.append(name)
    return ordered


def validate(topics):
    bad = []
    for name in topics:
        if len(name) > MAX_LEN:
            bad.append("%s（超过 %d 字符）" % (name, MAX_LEN))
        elif not TOPIC_RE.match(name):
            bad.append("%s（只允许小写字母/数字/连字符，且不以连字符开头）" % name)
    if len(topics) > MAX_TOPICS:
        bad.append("共 %d 个，超过上限 %d 个" % (len(topics), MAX_TOPICS))
    if bad:
        die("声明的 topic 不合法：\n  " + "\n  ".join(bad))


def resolve_token():
    for env in ("GH_TOKEN", "GITHUB_TOKEN"):
        if os.environ.get(env):
            return os.environ[env]
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        die("没有 GH_TOKEN/GITHUB_TOKEN，也调用不到 gh，无法取凭据")
    if out.returncode != 0 or not out.stdout.strip():
        die("取凭据失败，请设置 GH_TOKEN 或先 gh auth login")
    return out.stdout.strip()


def call(method, url, token, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        raw = urllib.request.urlopen(req, timeout=60).read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        if exc.code in (403, 404) and method == "PUT":
            die("写入 %s 被拒（HTTP %d）。topics 需要带 repo 权限的 PAT；"
                "Actions 内置的 GITHUB_TOKEN 只有 installation 权限，会返回 "
                "403 Resource not accessible by integration。\n%s"
                % (url, exc.code, detail))
        die("%s %s -> HTTP %d: %s" % (method, url, exc.code, detail))
    except urllib.error.URLError as exc:
        die("连不上 %s：%s" % (url, exc.reason))
    return json.loads(raw or b"{}")


def repo_slug(explicit):
    if explicit:
        return explicit
    remote = subprocess.run(["git", "remote", "get-url", "origin"],
                            capture_output=True, text=True)
    if remote.returncode != 0:
        die("当前目录不是 git 仓库，请用 --repo owner/name 指定")
    url = remote.stdout.strip()
    match = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?$", url)
    if not match:
        die("无法从 origin 解析 owner/repo：%s" % url)
    return match.group(1)


def main():
    parser = argparse.ArgumentParser(description="按 .github/topics.json 同步仓库 topics")
    parser.add_argument("--decl", default=".github/topics.json",
                        help="声明文件路径（默认 .github/topics.json）")
    parser.add_argument("--repo", help="owner/name，默认从 origin 解析")
    parser.add_argument("--apply", action="store_true", help="真的写回（默认只报告）")
    parser.add_argument("--prune", action="store_true",
                        help="删掉未声明的既有 topic（默认保留）")
    args = parser.parse_args()

    cfg = load_decl(args.decl)
    desired = desired_topics(args.decl, cfg)
    validate(desired)

    repo = repo_slug(args.repo)
    token = resolve_token()
    url = "%s/repos/%s/topics" % (API, repo)

    current = call("GET", url, token).get("names", [])
    current = [name.lower() for name in current]

    missing = [name for name in desired if name not in current]
    extra = [name for name in current if name not in desired]

    print("%s：现值 %d 个，声明 %d 个" % (repo, len(current), len(desired)))
    if missing:
        print("  缺（要加）：" + " ".join(missing))
    if extra:
        print("  多（未声明）：" + " ".join(extra) + ("" if args.prune else "  ← 保留"))

    if not missing and (not extra or not args.prune):
        print("  已一致，无需写入")
        return 0

    final = list(desired)
    if not args.prune:
        # 保留手工加过、但声明里没有的，避免脚本变成"删你没写的一切"
        final += [name for name in extra if name not in final]
    validate(final)

    if not args.apply:
        print("  未写入（加 --apply 生效）；最终会有 %d 个：%s"
              % (len(final), " ".join(final)))
        return 3

    result = call("PUT", url, token, {"names": final})
    written = result.get("names", [])
    print("  已写入 %d 个：%s" % (len(written), " ".join(written)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
