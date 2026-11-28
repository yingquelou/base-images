"""Alpine：suite 维度是补丁版本，架构由官方发布源现查。

- minirootfs：官方 minirootfs 原样下载，按架构合成一个多架构索引
- wsl：Dockerfile.alpine 基于 alpine:latest 派生的 WSL 镜像，固定 amd64
"""

from .. import api
from ..api import Spec, Variant, make_target

_NAME = "alpine"
_MINIROOTFS = Variant(
    name="minirootfs",
    kind="alpine-base",
    pipeline="alpine",
    script="scripts/publish-alpine-image.sh",
    builder="official",
    default=True,
    shell="sh",
    defer_arches=True,
)
_WSL = Variant(
    name="wsl",
    kind="wsl",
    pipeline="alpine",
    script="Dockerfile.alpine",
    builder="buildx",
    image="wsl:alpine",
    shell="sh",
    fixed_arches=("amd64",),
    platforms="linux/amd64",
)

VARIANTS = (_MINIROOTFS, _WSL)


class _VersionPattern:
    """裸词只有版本号/系列才归 Alpine（`3.24`、`3.24.4`），套件名归其它发行版。"""

    @staticmethod
    def match(token):
        return bool(api.VERSION_RE.match(token) or api.SERIES_RE.match(token))


def enumerate_targets(builder, suite_tokens):
    """默认只取官方最新稳定版，点名时才追加历史版本；wsl 固定跟随 alpine:latest。"""
    latest = api.alpine_latest_version()
    versions = []
    if latest:
        versions.append(latest)
    for token in api.suite_tokens_for(_NAME, suite_tokens,
                                      plain_pattern=_VersionPattern()):
        if api.VERSION_RE.match(token):
            version = token
        elif api.SERIES_RE.match(token):
            version = api.alpine_series_version(token)
            if not version:
                api.die("无法解析 Alpine %s 系列的最新补丁版本（v%s/releases 不可用或该系列不存在）"
                        % (token, token))
        else:
            api.die("Alpine 的套件维度是版本号（X.Y.Z）或系列（X.Y），无法识别：%s" % token)
        if version not in versions:
            versions.append(version)

    if not versions:
        api.die("无法从 %s/latest-stable 解析 Alpine 最新稳定版（网络不可用？）" % api.ALPINE_CDN)

    targets = []
    for version in versions:
        series = ".".join(version.split(".")[:2])
        aliases = [series]
        if version == latest:
            aliases.append("latest")
        targets.append(make_target(_NAME, _MINIROOTFS, version, builder, True, aliases))
    targets.append(make_target(_NAME, _WSL, "latest", builder, True, ["latest"]))
    return targets


def arches_for(suite, modern):
    return api.alpine_official_arches(suite)


SPEC = Spec(
    name=_NAME,
    order=40,
    variants=VARIANTS,
    enumerate=enumerate_targets,
    arches_for=arches_for,
    builders=(),          # 两个变体都固定了 builder（official / buildx），不参与 --builder
    family="apk",
)
