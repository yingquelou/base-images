#!/usr/bin/env python3
"""解析 docker-images 的构建范围，输出 GitHub Actions 矩阵。

仓库只管理“基本镜像 / Linux 分发本身”（gcc、python 之类基于基本镜像的派生变体由下游
仓库负责，契约见 docs/derivatives.md），一次构建的最小控制单位是四元组：

    <distro>-<suite/version>-<arch>-<variant>

四个维度从后往前依次省略，范围逐级放大：

    distro-suite-arch-variant   单个四元组（最精准）
    distro-suite-arch           该套件该架构的全部变体
    distro-suite                该套件的全部架构与变体
    distro                      该发行版的全部套件
    （全空）                     全量构建（需要 confirm 才放行）

本脚本是这套语义的唯一实现：工作流只负责把四个输入原样传进来，所有“有哪些套件、
每个套件有哪些架构、某次选择实际会构建几个任务”都在这里算，避免 workflow 里
再维护一份会漂移的清单。

用法：
  python3 scripts/build-plan.py --distro debian --suite bookworm --arch arm64
  python3 scripts/build-plan.py --suite "noble jammy" --variant rootfs
  python3 scripts/build-plan.py --distro deepin --suite crimson --arch arm64
  python3 scripts/build-plan.py --distro alpine --suite 3.24.4 --arch x86_64
  python3 scripts/build-plan.py --distro ubuntu --suite noble --github-output
  python3 scripts/build-plan.py --manifest manifest.json    # 给下游仓库的基础镜像清单

--github-output 时把矩阵与计数写进 $GITHUB_OUTPUT，其余输出（计划表）始终打到
stdout，便于本地预览和 Actions 日志核对。
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALPINE_CDN = "https://dl-cdn.alpinelinux.org/alpine"

DISTROS = ["debian", "ubuntu", "deepin", "alpine"]

# 变体 = 同一套件/架构下的镜像形态。仓库只做基本镜像，因此每个发行版的变体很少：
#   rootfs      debootstrap / mmdebstrap 生成的 Debian、Ubuntu、deepin 根文件系统
#   minirootfs  Alpine 官方 minirootfs（原样下载，不再加工）
#   wsl         Dockerfile.alpine 基于 alpine:latest 派生的 WSL 镜像（唯一带加工步骤的变体）
#
# 四元组里的 variant 是“这一层基础镜像的形态”。gcc、python 这类派生镜像的 variant 由
# 下游仓库使用，本仓库不构建（也不在这里枚举），契约见 docs/derivatives.md：
# 下游拿本仓库的 base 镜像（--manifest 给出完整引用）作为起点，再叠加自己的变体维度。
VARIANTS = {
    "debian": ["rootfs"],
    "ubuntu": ["rootfs"],
    "deepin": ["rootfs"],
    "alpine": ["minirootfs", "wsl"],
}
DEFAULT_VARIANT = {"debian": "rootfs", "ubuntu": "rootfs", "deepin": "rootfs",
                   "alpine": "minirootfs"}

# 归档套件（Debian）：官方 archive 里仍可下载 amd64/i386，但主线构建脚本不覆盖
ANCIENT_BUILDER = "scripts/debian-ancient.py"

# 默认的大范围护栏：超过这个任务数需要 confirmation，避免一次误触发把 60+ 个 job 跑起来
DEFAULT_MAX_JOBS = 20

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
SERIES_RE = re.compile(r"^\d+\.\d+$")

# 套件清单直接从构建脚本里读（唯一来源）。CI 上用系统 bash；在 Windows 上本地调试时
# 系统 bash 可能是 WSL 的启动器，可用 BUILD_PLAN_BASH 指到 Git Bash。
BASH = os.environ.get("BUILD_PLAN_BASH") or "bash"


def log(message):
    print(message)


def warn(message):
    print("WARN: %s" % message, file=sys.stderr)


def die(message):
    print("ERROR: %s" % message, file=sys.stderr)
    sys.exit(1)


def tokens(value):
    """空格/逗号分隔的输入统一拆成列表。"""
    if not value:
        return []
    return [item for item in value.replace(",", " ").split() if item]


def run_list(cmd, env_extra=None, what=""):
    env = dict(os.environ)
    env.update(env_extra or {})
    try:
        out = subprocess.check_output(cmd, cwd=ROOT, env=env, text=True, errors="replace",
                                      stderr=subprocess.PIPE)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        die("读取%s失败（%s）：%s" % (what or "套件清单", " ".join(cmd), detail.strip()))
    return out.split()


# ---------------------------------------------------------------- 套件清单来源
def shell_suites(script, modern=False):
    """读构建脚本里的套件清单（LIST_SUITES / LIST_MODERN），不执行任何构建。"""
    env = {
        "LIST_SUITES": "0" if modern else "1",
        "LIST_MODERN": "1" if modern else "0",
    }
    return run_list([BASH, script], env, "%s 的套件清单" % script)


def ancient_suites():
    return run_list(["python3", ANCIENT_BUILDER, "--list-suites"], None,
                    "%s 的套件清单" % ANCIENT_BUILDER)


# ---------------------------------------------------------------- 官方架构解析
def official_arches(distro, suite, modern):
    """读官方 Release 的 Architectures；返回 None 表示解析失败（网络/限流）。"""
    cmd = ["python3", "scripts/suite-arches.py", "--distro", distro, "--suite", suite,
           "--modern" if modern else "--legacy"]
    try:
        out = subprocess.check_output(cmd, cwd=ROOT, text=True, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as exc:
        warn("%s/%s 的官方架构解析失败：%s" % (distro, suite, (exc.stderr or "").strip()))
        return None
    return out.split()


def http_body(url, timeout=45):
    """取一个 index 页面的正文；失败返回空串（由调用方决定是降级还是报错）。"""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        warn("%s: %s" % (url, exc))
        return ""


def http_exists(url, attempts=3, timeout=30):
    """HEAD 探测；偶发超时/5xx 时重试，避免一次抖动把某个架构从集合里抹掉。"""
    for attempt in range(1, attempts + 1):
        try:
            request = urllib.request.Request(url, method="HEAD")
            with urllib.request.urlopen(request, timeout=timeout):
                return True
        except (urllib.error.URLError, OSError):
            if attempt == attempts:
                return False
            time.sleep(attempt)
    return False


def version_key(version):
    return tuple(int(part) for part in version.split("."))


def alpine_latest_version():
    body = http_body("%s/latest-stable/releases/x86_64/" % ALPINE_CDN)
    found = re.findall(r"alpine-minirootfs-(\d+\.\d+\.\d+)-x86_64\.tar\.gz", body)
    return max(found, key=version_key) if found else ""


def alpine_series_version(series):
    body = http_body("%s/v%s/releases/x86_64/" % (ALPINE_CDN, series))
    found = re.findall(r"alpine-minirootfs-(\d+\.\d+\.\d+)-x86_64\.tar\.gz", body)
    return max(found, key=version_key) if found else ""


def alpine_official_arches(version):
    """枚举 v<X.Y>/releases/ 下的架构目录，并逐个 HEAD 确认该补丁版本确有 minirootfs。

    探测失败的目录仍然计入（fail-open）：宁可让构建阶段报一次 404（可见、可重跑），
    也不要在计划阶段静默丢架构 —— 那会让标签少一个平台却看起来一切正常。
    """
    series = ".".join(version.split(".")[:2])
    body = http_body("%s/v%s/releases/" % (ALPINE_CDN, series))
    if not body:
        return None
    candidates = sorted({
        match.group(1) for match in re.finditer(r'href="([^"/]+)/"', body)
    } - {"..", "cloud"})
    arches = []
    for arch in candidates:
        url = ("%s/v%s/releases/%s/alpine-minirootfs-%s-%s.tar.gz"
               % (ALPINE_CDN, series, arch, version, arch))
        if http_exists(url):
            arches.append(arch)
        else:
            warn("无法确认 %s 是否存在，仍按官方架构计入：%s" % (url, arch))
            arches.append(arch)
    return arches or None


# ---------------------------------------------------------------- 目标宇宙
def entry(distro, suite, variant, kind, script, builder, modern, aliases=()):
    return {
        "distro": distro,
        "suite": suite,
        "variant": variant,
        "kind": kind,
        "script": script,
        "builder": builder,
        "modern": modern,
        "aliases": sorted(set(aliases)),
    }


def debian_entries(builder):
    entries = []
    script = "scripts/debian-%s.sh" % builder
    modern = set(shell_suites(script, modern=True))
    for suite in shell_suites(script):
        entries.append(entry("debian", suite, "rootfs", "rootfs", script, builder,
                             suite in modern))
    # 远古套件（buzz…slink）由独立构建器负责，与 builder 选择无关，只有 i386
    for suite in ancient_suites():
        entries.append(entry("debian", suite, "rootfs", "ancient", ANCIENT_BUILDER,
                             "ancient", False))
    return entries


def ubuntu_entries(builder):
    entries = []
    script = "scripts/ubuntu-%s.sh" % builder
    modern = set(shell_suites(script, modern=True))
    for suite in shell_suites(script):
        entries.append(entry("ubuntu", suite, "rootfs", "rootfs", script, builder,
                             suite in modern))
    return entries


def deepin_entries():
    """deepin 只有 mmdebstrap 版：debootstrap 的套件脚本里没有 deepin 的代号。"""
    script = "scripts/deepin-mmdebstrap.sh"
    return [entry("deepin", suite, "rootfs", "rootfs", script, "mmdebstrap", True)
            for suite in shell_suites(script)]


def alpine_entries(requested):
    """Alpine 的 suite 维度是补丁版本：默认只取官方最新稳定版，点名时才追加历史版本。"""
    latest = alpine_latest_version()
    versions = []
    if latest:
        versions.append(latest)
    for token in requested:
        if VERSION_RE.match(token):
            version = token
        elif SERIES_RE.match(token):
            version = alpine_series_version(token)
            if not version:
                die("无法解析 Alpine %s 系列的最新补丁版本（v%s/releases 不可用或该系列不存在）"
                    % (token, token))
        else:
            die("Alpine 的套件维度是版本号（X.Y.Z）或系列（X.Y），无法识别：%s" % token)
        if version not in versions:
            versions.append(version)

    if not versions:
        die("无法从 %s/latest-stable 解析 Alpine 最新稳定版（网络不可用？）" % ALPINE_CDN)

    entries = []
    for version in versions:
        series = ".".join(version.split(".")[:2])
        aliases = [series]
        if version == latest:
            aliases.append("latest")
        entries.append(entry("alpine", version, "minirootfs", "alpine-base",
                             "scripts/publish-alpine-image.sh", "official", True,
                             aliases))
    # wsl 变体固定跟随 alpine:latest，只有 amd64，不参与版本维度
    entries.append(entry("alpine", "latest", "wsl", "wsl", "Dockerfile.alpine",
                         "buildx", True, ["latest"]))
    return entries


def universe(builder, suite_tokens, distros):
    """只枚举选中的发行版：没选 alpine 时不该因为 dl-cdn 抽风而失败。"""
    selected = []
    for distro in distros:
        if distro == "debian":
            selected += debian_entries(builder)
        elif distro == "ubuntu":
            selected += ubuntu_entries(builder)
        elif distro == "deepin":
            selected += deepin_entries()
        else:
            alpine_tokens = []
            for token in suite_tokens:
                name, _, rest = token.partition(":")
                if name == "alpine" and rest:
                    alpine_tokens.append(rest)
                elif not rest and (VERSION_RE.match(token) or SERIES_RE.match(token)):
                    alpine_tokens.append(token)
            selected += alpine_entries(alpine_tokens)
    return selected


# ---------------------------------------------------------------- 过滤
def wanted_distros(value):
    requested = tokens(value)
    if not requested:
        return list(DISTROS)
    unknown = [item for item in requested if item not in DISTROS]
    if unknown:
        die("未知发行版：%s（可选：%s）" % (" ".join(unknown), " ".join(DISTROS)))
    return [distro for distro in DISTROS if distro in requested]


def match_suite(target, token):
    distro, _, suite = token.partition(":")
    if suite:
        candidate = suite
        if target["distro"] != distro:
            return False
    else:
        candidate = token
    return candidate == target["suite"] or candidate in target["aliases"]


def filter_suites(entries, suite_tokens):
    if not suite_tokens:
        return entries
    kept = [item for item in entries if any(match_suite(item, tok) for tok in suite_tokens)]
    if kept:
        return kept
    names = sorted({"%s:%s" % (item["distro"], item["suite"]) for item in entries})
    die("套件过滤没有匹配到任何目标：%s\n可选值（%d 个）：%s"
        % (" ".join(suite_tokens), len(names), " ".join(names)))


def base_variants():
    return sorted({variant for variants in VARIANTS.values() for variant in variants})


def filter_variants(entries, variant_tokens):
    if not variant_tokens:
        return entries
    known = set(base_variants())
    unknown = [item for item in variant_tokens if item not in known]
    if unknown:
        # gcc/python 这类派生变体归下游仓库：不在这里静默接受，也不报成“写错了”
        die("本仓库不构建这些变体：%s\n本仓库的基本镜像变体只有：%s\n"
            "gcc、python 这类派生镜像由下游仓库基于本仓库的镜像构建（契约见 "
            "docs/derivatives.md），用 --manifest 取基础镜像引用。"
            % (" ".join(unknown), " ".join(base_variants())))
    kept = [item for item in entries if item["variant"] in variant_tokens]
    if not kept:
        die("变体过滤 %s 与所选套件没有交集；可用的变体：%s"
            % (" ".join(variant_tokens),
               " ".join(sorted({item["variant"] for item in entries}))))
    return kept


def resolve_arrays(entries, explicit_suites):
    """给每个目标填上官方架构集合；解析失败的套件按是否被点名区别处理。"""
    resolved = []
    for item in entries:
        if item["kind"] == "ancient":
            arches = ["i386"]
        elif item["kind"] == "wsl":
            arches = ["amd64"]
        elif item["kind"] == "alpine-base":
            arches = alpine_official_arches(item["suite"])
            if arches is None:
                if explicit_suites:
                    die("Alpine %s 的官方架构解析失败（dl-cdn 不可达或该版本已下架）"
                        % item["suite"])
                warn("跳过 alpine %s：官方架构解析失败" % item["suite"])
                continue
        else:
            arches = official_arches(item["distro"], item["suite"], item["modern"])
            if arches is None:
                if explicit_suites:
                    die("%s/%s 的官方架构解析失败（发行版归档源不可达？）"
                        % (item["distro"], item["suite"]))
                warn("跳过 %s/%s：官方架构解析失败" % (item["distro"], item["suite"]))
                continue
        item["official"] = list(arches)
        resolved.append(item)
    return resolved


def filter_arches(entries, arch_tokens):
    if not arch_tokens:
        for item in entries:
            # Alpine 未指定架构时把枚举交给发布脚本（构建时下载前现查），计划阶段的
            # HEAD 探测只用于展示，不当作构建依据
            item["build"] = [] if item["kind"] == "alpine-base" else list(item["official"])
        return entries

    known = sorted({arch for item in entries for arch in item["official"]})
    unknown = [item for item in arch_tokens if item not in known]
    if unknown:
        die("所选套件没有这些架构：%s\n可用架构：%s"
            % (" ".join(unknown), " ".join(known)))

    kept = []
    for item in entries:
        build = [arch for arch in item["official"] if arch in arch_tokens]
        if not build:
            warn("%s/%s 没有 %s，跳过该套件"
                 % (item["distro"], item["suite"], " ".join(arch_tokens)))
            continue
        item["build"] = build
        kept.append(item)
    if not kept:
        die("架构过滤 %s 与所选套件没有交集" % " ".join(arch_tokens))
    return kept


# ---------------------------------------------------------------- 别名（latest/lts）
def fetch_text(url, parse):
    try:
        with urllib.request.urlopen(url, timeout=60) as resp:
            return parse(resp.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001 - 网络问题只降级，不影响计划本身
        warn("%s: %s" % (url, exc))
        return ""


def parse_codename(text):
    for line in text.splitlines():
        if line.startswith("Codename: "):
            return line.split(": ", 1)[1].strip()
    return ""


def parse_newest_supported(text):
    best = None
    for block in text.split("\n\n"):
        fields = {}
        for line in block.splitlines():
            if ": " in line:
                key, value = line.split(": ", 1)
                fields[key] = value
        if fields.get("Supported") != "1":
            continue
        version = fields.get("Version", "").split()[0]
        dist = fields.get("Dist", "")
        try:
            key = version_key(version)
        except ValueError:
            continue
        if dist and (best is None or key > best[0]):
            best = (key, dist)
    return best[1] if best else ""


def promote_targets(entries):
    """只给本次真的构建到的套件生成别名，避免每天几次“目标不存在”的空操作。"""
    built = {(item["distro"], item["suite"]) for item in entries
             if item["kind"] in ("rootfs", "ancient")}
    if not built:
        return "", ""

    debian_stable = fetch_text("https://deb.debian.org/debian/dists/stable/Release",
                               parse_codename)
    debian_oldstable = fetch_text("https://deb.debian.org/debian/dists/oldstable/Release",
                                  parse_codename)
    ubuntu_latest = fetch_text("https://changelogs.ubuntu.com/meta-release",
                               parse_newest_supported)
    ubuntu_lts = fetch_text("https://changelogs.ubuntu.com/meta-release-lts",
                            parse_newest_supported)

    latest = []
    lts = []
    for distro, suite in (("debian", debian_stable), ("ubuntu", ubuntu_latest)):
        if suite and (distro, suite) in built:
            latest.append("%s:%s" % (distro, suite))
    for distro, suite in (("debian", debian_oldstable), ("ubuntu", ubuntu_lts)):
        if suite and (distro, suite) in built:
            lts.append("%s:%s" % (distro, suite))
    return " ".join(latest), " ".join(lts)


# ---------------------------------------------------------------- 输出
def job_name(item):
    suffix = "" if item["variant"] == DEFAULT_VARIANT[item["distro"]] else "@" + item["variant"]
    return "%s/%s%s" % (item["distro"], item["suite"], suffix)


def matrix_entry(item, reuse_mode="auto"):
    if reuse_mode == "never":
        reuse = False
    elif reuse_mode == "always":
        reuse = True
    else:
        # 只重建部分架构时必须把已发布的其余架构并回来，否则标签会丢掉平台；
        # build 为空表示“交给构建脚本按官方全集枚举”，不属于增量场景
        reuse = bool(item["build"]) and item["build"] != item["official"]

    data = {
        "name": job_name(item),
        "distro": item["distro"],
        "suite": item["suite"],
        "variant": item["variant"],
        "kind": item["kind"],
        "script": item["script"],
        "builder": item["builder"],
        "build": " ".join(item["build"]),
        "official": " ".join(item["official"]),
        "reuse": reuse,
    }
    if item["kind"] == "wsl":
        data["platforms"] = "linux/amd64"
    if item["kind"] == "alpine-base":
        data["version"] = item["suite"]
    return data


def describe(entries, reuse_mode="auto"):
    lines = []
    for item in entries:
        extra = []
        if item["kind"] == "ancient":
            extra.append("远古构建器")
        if item["variant"] != DEFAULT_VARIANT[item["distro"]]:
            extra.append("变体 %s" % item["variant"])
        arches = " ".join(item["build"])
        if not item["build"]:
            arches = "官方 %d 个架构" % len(item["official"])
            extra.append("架构交给构建脚本现查")
        elif item["build"] != item["official"]:
            if reuse_mode == "never":
                extra.append("官方 %d 个架构，本次只构建 %d 个（标签上其余平台会被覆盖）"
                             % (len(item["official"]), len(item["build"])))
            else:
                extra.append("官方 %d 个架构，本次只构建 %d 个（增量合并已有索引）"
                             % (len(item["official"]), len(item["build"])))
        lines.append("  %-28s %-34s %s%s"
                     % (job_name(item), arches, item["script"],
                        ("  [%s]" % "；".join(extra)) if extra else ""))
    return lines


def image_ref(item, registry, owner):
    """发布后的完整镜像引用（与 publish-rootfs.sh / publish-alpine-image.sh 的命名一致）。"""
    if item["kind"] == "wsl":
        return "%s/%s/wsl:alpine" % (registry, owner)
    if item["kind"] == "alpine-base":
        return "%s/%s/alpine:%s" % (registry, owner, item["suite"])
    return "%s/%s/%s:%s" % (registry, owner, item["distro"], item["suite"])


def build_manifest(entries, latest_targets, lts_targets):
    """给下游仓库（gcc/python 等派生镜像）的机器可读清单。

    下游只需要两件事：某个四元组对应哪个镜像引用、该引用发布过哪些架构。
    因此这里不做任何“派生变体”的枚举——派生变体的清单属于下游仓库自己。
    """
    registry = os.environ.get("IMAGE_REGISTRY", "ghcr.io")
    owner = os.environ.get("IMAGE_OWNER", "yingquelou")
    targets = []
    for item in entries:
        tags = [item["suite"]] + list(item["aliases"])
        targets.append({
            "distro": item["distro"],
            "suite": item["suite"],
            "variant": item["variant"],
            "kind": item["kind"],
            "image": image_ref(item, registry, owner),
            "tags": tags,
            "arches": list(item["official"]),
        })
    return {
        "schema": 1,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "registry": "%s/%s" % (registry, owner),
        "base_variants": {distro: list(variants) for distro, variants in VARIANTS.items()},
        "targets": targets,
        "aliases": {"latest": latest_targets.split(), "lts": lts_targets.split()},
        "derived": {
            "built_here": False,
            "note": "gcc、python 等派生变体由下游仓库基于 targets 里的 image 构建，"
                    "本仓库不构建、也不在此枚举；契约见 docs/derivatives.md",
        },
    }


def emit_github_output(pairs):
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        warn("没有 GITHUB_OUTPUT，跳过高输出（本地预览模式）")
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in pairs:
            handle.write("%s=%s\n" % (key, value))


def main(argv):
    parser = argparse.ArgumentParser(
        description="按四元组（distro-suite-arch-variant）解析构建范围",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--distro", default="", help="debian/ubuntu/deepin/alpine，留空=全部")
    parser.add_argument("--suite", default="",
                        help="套件/版本，可写 suite 或 distro:suite，留空=该发行版全部"
                             "（Alpine 留空=官方最新稳定版）")
    parser.add_argument("--arch", default="", help="架构，留空=官方该套件的全部架构")
    parser.add_argument("--variant", default="",
                        help="基础镜像变体（rootfs/minirootfs/wsl），留空=全部；"
                             "gcc/python 等派生变体在下游仓库构建")
    parser.add_argument("--builder", default="debootstrap", choices=["debootstrap", "mmdebstrap"],
                        help="rootfs 变体的构建器（不改变四元组，只换实现）")
    parser.add_argument("--reuse", default="auto", choices=["auto", "always", "never"],
                        help="是否把已发布索引里的其他架构合并回来：auto=只在只重建部分架构时"
                             "合并（默认）；always/never 用于特殊场景兜底")
    parser.add_argument("--github-output", action="store_true",
                        help="把矩阵写入 $GITHUB_OUTPUT")
    parser.add_argument("--manifest", nargs="?", const="-", default=None, metavar="PATH",
                        help="输出给下游仓库的 JSON 清单（省略路径=stdout），"
                             "只描述基础镜像，不含 gcc/python 等派生变体")
    parser.add_argument("--confirm", action="store_true",
                        help="确认本次计划超过 --max-jobs 阈值")
    env_max = os.environ.get("MAX_JOBS", "").strip()
    parser.add_argument("--max-jobs",
                        type=int,
                        default=int(env_max) if env_max.isdigit() else DEFAULT_MAX_JOBS,
                        help="大范围护栏：任务数超过该值需要 --confirm（默认 %d）" % DEFAULT_MAX_JOBS)
    args = parser.parse_args(argv)

    distros = wanted_distros(args.distro)
    suite_tokens = tokens(args.suite)
    variant_tokens = tokens(args.variant)
    arch_tokens = tokens(args.arch)

    # 点名带发行版前缀的套件时，先确认该发行版在本次范围内，避免静默忽略
    for token in suite_tokens:
        name, _, rest = token.partition(":")
        if rest and name in DISTROS and name not in distros:
            die("%s 属于 %s，但 --distro 只选了 %s" % (token, name, " ".join(distros)))

    entries = universe(args.builder, suite_tokens, distros)
    entries = filter_suites(entries, suite_tokens)
    entries = filter_variants(entries, variant_tokens)

    # 护栏放在解析官方架构之前：任务数只取决于目标个数，先把明显过大的范围挡掉，
    # 免得为了打印一张表去请求 60 多个 Release。
    if len(entries) > args.max_jobs and not args.confirm:
        print("", file=sys.stderr)
        print("计划范围超过护栏（%d > %d 个任务）：" % (len(entries), args.max_jobs),
              file=sys.stderr)
        for item in entries:
            print("  %s/%s%s" % (item["distro"], item["suite"],
                                 "" if item["variant"] == DEFAULT_VARIANT[item["distro"]]
                                 else "@" + item["variant"]), file=sys.stderr)
        die("范围过大，请缩小四元组（例如补 --distro/--suite/--arch），"
            "或确需大范围时打开 confirm")

    entries = resolve_arrays(entries, explicit_suites=bool(suite_tokens))
    if not entries:
        die("没有任何可构建目标（检查 distro/suite/variant 组合）")
    entries = filter_arches(entries, arch_tokens)
    entries.sort(key=lambda item: (DISTROS.index(item["distro"]), item["suite"], item["variant"]))

    # 同一 (distro, suite) 只应该出现一次；重复说明宇宙构造有问题，直接暴露
    seen = set()
    for item in entries:
        key = (item["distro"], item["suite"], item["variant"])
        if key in seen:
            die("目标重复：%s/%s/%s" % key)
        seen.add(key)

    total = len(entries)
    rootfs = [item for item in entries if item["kind"] in ("rootfs", "ancient")]
    alpine = [item for item in entries if item["kind"] in ("alpine-base", "wsl")]
    latest_targets, lts_targets = promote_targets(entries)

    print("构建计划（四元组：distro-suite-arch-variant）")
    print("  范围：distro=%s suite=%s arch=%s variant=%s builder=%s%s"
          % (" ".join(distros) if distros else "all",
             " ".join(suite_tokens) or "all",
             " ".join(arch_tokens) or "all",
             " ".join(variant_tokens) or "all",
             args.builder + ("（deepin 固定 mmdebstrap）" if "deepin" in distros else ""),
             "" if args.reuse == "auto" else " reuse=%s" % args.reuse))
    print("  目标 %d 个（rootfs %d / alpine %d）："
          % (total, len(rootfs), len(alpine)))
    for line in describe(entries, args.reuse):
        print(line)
    if latest_targets or lts_targets:
        print("  别名：latest=[%s] lts=[%s]" % (latest_targets, lts_targets))

    if args.manifest is not None:
        payload = build_manifest(entries, latest_targets, lts_targets)
        text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        if args.manifest == "-":
            print(text, end="")
        else:
            with open(args.manifest, "w", encoding="utf-8") as handle:
                handle.write(text)
            print("清单已写入 %s（%d 个目标）" % (args.manifest, len(payload["targets"])))
        # 同时要矩阵时（Actions 的常规用法）继续往下走，避免为了清单再解析一遍官方架构
        if not args.github_output:
            return 0

    def matrix(items):
        if not items:
            # 哨兵条目：矩阵为空时 GitHub 会直接报错，这里给一个不会被执行到的占位
            return json.dumps({"include": [{"name": "noop", "kind": "noop",
                                            "distro": "", "suite": "", "variant": "",
                                            "script": "", "build": "", "official": "",
                                            "reuse": False}]}, separators=(",", ":"))
        return json.dumps({"include": [matrix_entry(item, args.reuse) for item in items]},
                          separators=(",", ":"))

    if args.github_output:
        emit_github_output([
            ("rootfs_matrix", matrix(rootfs)),
            ("rootfs_count", str(len(rootfs))),
            ("alpine_matrix", matrix(alpine)),
            ("alpine_count", str(len(alpine))),
            ("latest_targets", latest_targets),
            ("lts_targets", lts_targets),
            ("total", str(total)),
        ])
    else:
        print("\n--json--")
        print(json.dumps({"rootfs": [matrix_entry(item, args.reuse) for item in rootfs],
                          "alpine": [matrix_entry(item, args.reuse) for item in alpine]},
                         indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
