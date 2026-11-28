"""四元组构建计划的公共类型与工具。

本包把「有哪些发行版、每个发行版有哪些套件/变体、每个套件有哪些架构」收敛成
**一发行版一文件**的声明式结构（`specs/` 目录），`build-plan.py` 只做通用解析。

新增一个发行版 = 在 `specs/` 下加一个模块；新增一个变体 = 改该发行版模块里的
`VARIANTS`。两边都不需要动引擎、工作流的 job 结构或发布脚本的枚举。
"""

import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ALPINE_CDN = "https://dl-cdn.alpinelinux.org/alpine"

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


def ancient_suites(builder="scripts/debian-ancient.py"):
    return run_list(["python3", builder, "--list-suites"], None,
                    "%s 的套件清单" % builder)


# ---------------------------------------------------------------- 官方架构解析
def release_arches(distro, suite, modern):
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


# ---------------------------------------------------------------- 声明式模型
@dataclass(frozen=True)
class Variant:
    """一个基础镜像变体（四元组的最后一维）。

    pipeline  决定走哪条 CI 管线：`rootfs`（构建脚本 + publish-rootfs.sh）
              或 `alpine`（官方 minirootfs 下载 + publish-alpine-image.sh / buildx）
    kind      管线内的具体形态（rootfs / ancient / alpine-base），
              工作流用它区分子步骤，新增 kind 时只需在对应管线里加分支
    script    构建入口，支持 {builder} 占位；alpine 的下载型变体忽略它
    builder   固定构建器；None 表示跟随 --builder
    image     发布后的镜像名模板（{distro} / {suite} 占位）
    fixed_arches  非空表示不查官方 Release（远古套件这类架构已知、不随 Release 变的变体）
    defer_arches  未点名架构时把枚举交给发布脚本（下载型变体，避免计划阶段 HEAD 抖动）
    platforms 需要 buildx 时给 docker 平台串
    """

    name: str
    kind: str
    pipeline: str = "rootfs"
    script: str = ""
    builder: Optional[str] = None
    default: bool = False
    image: str = "{distro}:{suite}"
    shell: str = "bash"
    fixed_arches: Sequence[str] = ()
    defer_arches: bool = False
    platforms: str = ""


@dataclass
class Target:
    """一个待构建的具体目标（四元组的一次实例）。"""

    distro: str
    suite: str
    variant: str
    kind: str
    script: str
    builder: str
    modern: bool = True
    aliases: Sequence[str] = ()
    pipeline: str = "rootfs"
    image: str = "{distro}:{suite}"
    shell: str = "bash"
    fixed_arches: Sequence[str] = ()
    defer_arches: bool = False
    platforms: str = ""
    official: list = field(default_factory=list)
    build: list = field(default_factory=list)


def make_target(spec_name, variant, suite, builder, modern=True, aliases=(),
                fixed_arches=None):
    """按变体声明拼一个 Target，避免每个 spec 重复搬字段。"""
    return Target(
        distro=spec_name,
        suite=suite,
        variant=variant.name,
        kind=variant.kind,
        script=variant.script.format(builder=builder) if variant.script else "",
        builder=variant.builder or builder,
        modern=modern,
        aliases=list(aliases),
        pipeline=variant.pipeline,
        image=variant.image,
        shell=variant.shell,
        fixed_arches=tuple(variant.fixed_arches if fixed_arches is None
                           else fixed_arches),
        defer_arches=variant.defer_arches,
        platforms=variant.platforms,
    )


@dataclass
class Spec:
    """一个发行版的全部可构建信息。

    name        发行版名（四元组第一维），也是镜像名
    variants    变体列表（最后一个维度）
    enumerate    (builder, suite_tokens) -> list[Target]
    arches_for   (suite, modern) -> 官方架构列表；None 表示解析失败
    promote      built 集合 -> (latest 目标, lts 目标)，只给本次真构建到的套件
    release_sources  suite -> 官方 Release URL 列表（suite-arches.py 用）；
                      None 表示该发行版不靠 Release 声明架构（例如 Alpine 的发布源）
    builders     --builder 的可选实现集合；只有变体没固定 builder 时才用得上。
                 新发行版用别的构建器（dnf/zypper/…）时在这里登记，CLI 会自动收录
    ci_packages  该发行版在 CI runner 上额外需要的系统包（例如自己的 keyring），
                 会随矩阵发给工作流，新增发行版不需要改工作流
    family       包管理器族（`deb` / `apk` …）。下游派生仓库靠它选安装命令，
                 不必按发行版名写死分支，新发行版进同一个族就自动可派生
    note         计划表头里的额外说明（例如 builder 被固定）
    order        计划表里的排序权重，同时决定矩阵顺序
    """

    name: str
    variants: Sequence[Variant]
    enumerate: Callable[[str, Sequence[str]], list]
    arches_for: Callable[[str, bool], Optional[list]]
    promote: Optional[Callable[[set], tuple]] = None
    release_sources: Optional[Callable[[str], list]] = None
    builders: Sequence[str] = ("debootstrap", "mmdebstrap")
    ci_packages: Sequence[str] = ()
    family: str = "deb"
    note: str = ""
    order: int = 100

    def variant(self, name):
        for item in self.variants:
            if item.name == name:
                return item
        return None

    @property
    def default_variant(self):
        for item in self.variants:
            if item.default:
                return item.name
        return self.variants[0].name

    @property
    def variant_names(self):
        return [item.name for item in self.variants]


def suite_tokens_for(spec_name, suite_tokens, plain_pattern=None):
    """挑出属于本发行版的套件词。

    `distro:suite` 形式只看前缀；裸词在给了 plain_pattern 时按格式判断（例如 Alpine 的
    版本号），否则交给该发行版自己的套件清单去匹配（debian/ubuntu 走 filter_suites）。
    """
    picked = []
    for token in suite_tokens:
        name, _, rest = token.partition(":")
        if rest:
            if name == spec_name:
                picked.append(rest)
        elif plain_pattern is not None and plain_pattern.match(token):
            picked.append(token)
    return picked


# ---------------------------------------------------------------- 最新版本别名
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


def primary(sequence):
    """取列表首元素，空列表返回空串（别名模板用）。"""
    return sequence[0] if sequence else ""
