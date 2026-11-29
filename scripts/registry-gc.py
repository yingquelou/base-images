#!/usr/bin/env python3
"""回收 GHCR 包里的无效版本：孤儿清单 + 只带中间标签（staging-*）的版本。

为什么需要它：一个多架构镜像在 GHCR 里是「索引 + 若干子清单」，每个清单都是包的一个
"version"。索引有标签，子清单没有；构建过程中还可能临时产生内部标签。时间一长，包版本
列表里全是这些不该被人看见的东西。

判定标准很简单：**从「真实标签」出发能走到的版本留下，其余删掉**。

- 真实标签 = 不匹配 --internal-pattern 的标签（默认 `staging-` 前缀算内部标签）
- 沿索引/清单列表递归展开，子清单也算可达
- 只带内部标签、或完全没标签的版本都在删除范围内
- --min-age-hours 给在飞行中的构建留窗口（默认 6 小时）

默认只打印计划，加 --apply 才真删。删除需要令牌带 `delete:packages`（PAT）或
`packages: write`（Actions 的 GITHUB_TOKEN）。

用法：
  GH_TOKEN=... python3 scripts/registry-gc.py --owner yingquelou \\
      --package debian --package alpine
  GH_TOKEN=... python3 scripts/registry-gc.py --owner yingquelou --package gcc --apply
"""

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "https://api.github.com"
REGISTRY = "https://ghcr.io"
MANIFEST_ACCEPT = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])
INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)


class ApiError(Exception):
    def __init__(self, status, detail):
        super().__init__("%s %s" % (status, detail))
        self.status = status
        self.detail = detail


def token():
    value = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not value:
        sys.exit("缺少 GH_TOKEN / GITHUB_TOKEN")
    return value


def request(path, method="GET", token_value=None):
    req = urllib.request.Request(API + path, method=method)
    req.add_header("Authorization", "Bearer %s" % (token_value or token()))
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        raise ApiError(exc.code, exc.read().decode("utf-8", "replace")[:200])
    except urllib.error.URLError as exc:
        raise ApiError(0, str(exc))


def api(path, method="GET", token_value=None):
    try:
        return request(path, method, token_value)
    except ApiError as exc:
        sys.exit("API %s %s 失败：%s %s" % (method, path, exc.status, exc.detail))


def versions_prefix(owner, package, token_value):
    """定位 packages 端点。

    本地/PAT 走 `/user`；Actions 里的 GITHUB_TOKEN 不是包所有者，`/user` 会 403，
    这时退回 `/users/<owner>`。
    """
    suffix = "/packages/container/%s/versions?per_page=1" % urllib.parse.quote(package)
    errors = []
    for prefix in ("/user", "/users/%s" % owner):
        try:
            request(prefix + suffix, token_value=token_value)
            return prefix
        except ApiError as exc:
            if exc.status not in (403, 404):
                raise
            errors.append("%s → %s" % (prefix, exc.status))
    sys.exit("拿不到 %s 的版本列表（%s）；令牌需要 read:packages" % (package, "，".join(errors)))


def login(token_value):
    try:
        me = request("/user", token_value=token_value)
    except ApiError:
        return ""
    return me.get("login") or ""


def registry_token(repo, username, token_value):
    """GHCR 的 token 交换：Basic 认证换一个短期 Bearer。"""
    query = urllib.parse.urlencode(
        {"service": "ghcr.io", "scope": "repository:%s:pull" % repo})
    req = urllib.request.Request("%s/token?%s" % (REGISTRY, query))
    raw = ("%s:%s" % (username, token_value)).encode()
    req.add_header("Authorization", "Basic %s" % base64.b64encode(raw).decode())
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read()).get("token", "")
    except urllib.error.HTTPError as exc:
        sys.exit("换取 registry 令牌失败：%s" % exc.code)


def manifest_of(repo, digest, bearer):
    """取一个清单，返回 (mediaType, 子 digest 列表, 字节数)。"""
    url = "%s/v2/%s/manifests/%s" % (REGISTRY, repo, digest)
    req = urllib.request.Request(url, method="GET")
    req.add_header("Authorization", "Bearer %s" % bearer)
    req.add_header("Accept", MANIFEST_ACCEPT)
    data = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read())
            break
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return "", [], 0
            if attempt == 2:
                sys.exit("读取 %s@%s 失败：%s" % (repo, digest, exc.code))
            time.sleep(1 + attempt)
        except urllib.error.URLError:
            if attempt == 2:
                sys.exit("读取 %s@%s 超时" % (repo, digest))
            time.sleep(1 + attempt)
    children = [item["digest"] for item in (data.get("manifests") or [])]
    size = sum(int(item.get("size") or 0) for item in (data.get("manifests") or []))
    if not children:
        size = sum(int(layer.get("size") or 0) for layer in (data.get("layers") or []))
    return data.get("mediaType", ""), children, size


def list_versions(prefix, package, token_value):
    versions = []
    page = 1
    while True:
        chunk = api("%s/packages/container/%s/versions?per_page=100&page=%d"
                    % (prefix, urllib.parse.quote(package), page), token_value=token_value)
        if not chunk:
            break
        versions.extend(chunk)
        if len(chunk) < 100:
            break
        page += 1
    return versions


def tags_of(item):
    return (item.get("metadata") or {}).get("container", {}).get("tags") or []


def is_internal(tag, patterns):
    return any(tag.startswith(prefix) for prefix in patterns)


def plan_package(owner, package, patterns, token_value, username):
    prefix = versions_prefix(owner, package, token_value)
    versions = list_versions(prefix, package, token_value)
    if not versions:
        return None

    roots = [item for item in versions
             if any(not is_internal(tag, patterns) for tag in tags_of(item))]
    if not roots:
        sys.exit("%s 没有任何真实标签，拒绝回收（会删空整个包）" % package)

    repo = "%s/%s" % (owner, package)
    bearer = registry_token(repo, username, token_value)

    protected = set()
    pending = [item["name"] for item in roots]
    while pending:
        digest = pending.pop()
        if digest in protected:
            continue
        protected.add(digest)
        media, children, _ = manifest_of(repo, digest, bearer)
        if media in INDEX_TYPES:
            pending.extend(children)

    return {
        "package": package,
        "prefix": prefix,
        "versions": len(versions),
        "keep": len(protected),
        "delete": [item for item in versions if item["name"] not in protected],
    }


def age_hours(item):
    stamp = item.get("updated_at") or item.get("created_at") or ""
    try:
        when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return 0.0
    return (datetime.now(timezone.utc) - when).total_seconds() / 3600.0


def main(argv):
    parser = argparse.ArgumentParser(description="回收 GHCR 包里的孤儿清单与内部标签版本")
    parser.add_argument("--owner", default=os.environ.get("IMAGE_OWNER", "yingquelou"))
    parser.add_argument("--package", action="append", required=True,
                        help="包名，可重复（debian、gcc …）")
    parser.add_argument("--internal-pattern", default="staging-",
                        help="内部标签前缀，逗号分隔，默认 staging-（这些标签不保护版本）")
    parser.add_argument("--min-age-hours", type=float, default=6.0,
                        help="比这更新的版本先不动，避免和飞行中的构建抢（默认 6 小时）")
    parser.add_argument("--apply", action="store_true", help="真的删除，否则只打印计划")
    parser.add_argument("--json", action="store_true", help="机器可读输出")
    args = parser.parse_args(argv)

    token_value = token()
    username = login(token_value) or args.owner
    patterns = [item for item in args.internal_pattern.split(",") if item]

    report = []
    for package in args.package:
        result = plan_package(args.owner, package, patterns, token_value, username)
        if result is None:
            print("%s：没有版本，跳过" % package, file=sys.stderr)
            continue

        fresh = [item for item in result["delete"] if age_hours(item) < args.min_age_hours]
        doomed = [item for item in result["delete"] if age_hours(item) >= args.min_age_hours]

        if not args.json:
            print("%s：%d 个版本，可达 %d，待删 %d%s"
                  % (package, result["versions"], result["keep"], len(doomed),
                     "（另有 %d 个太新，本次不动）" % len(fresh) if fresh else ""))
        if args.apply:
            for item in doomed:
                api("%s/packages/container/%s/versions/%s"
                    % (result["prefix"], urllib.parse.quote(package), item["id"]),
                    method="DELETE", token_value=token_value)
                if not args.json:
                    print("  删除 %s %s" % (item["name"][:19], ",".join(tags_of(item)) or "(无标签)"))

        report.append({
            "package": package,
            "versions": result["versions"],
            "keep": result["keep"],
            "delete": len(doomed),
            "skipped_fresh": len(fresh),
            "applied": bool(args.apply),
        })

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
