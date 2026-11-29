"""Alpine：suite 维度是补丁版本，架构由官方发布源现查。

- minirootfs：官方 minirootfs 原样下载，按架构合成一个多架构索引

WSL 定制镜像（`wsl:alpine`）不在这里：WSL 专有的 wsl.conf / 发行版图标不属于「纯 OCI
分发基础镜像」的职责，已移交给 wsl-dockerd-rootfs 仓库维护。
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

VARIANTS = (_MINIROOTFS,)


class _VersionPattern:
    """裸词只有版本号/系列才归 Alpine（`3.24`、`3.24.4`），套件名归其它发行版。"""

    @staticmethod
    def match(token):
        return bool(api.VERSION_RE.match(token) or api.SERIES_RE.match(token))


def enumerate_targets(builder, suite_tokens):
    """不点名时取官方最新稳定版；点名则只构建点名的版本，范围不隐式放大。

    latest 仍然要解析：`alpine:latest` 别名只在该版本恰好是官方最新稳定版时才移动
    （见 publish-alpine-image.sh），所以即使只重发一个历史补丁也需要它。
    """
    latest = api.alpine_latest_version()
    versions = []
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
        if not latest:
            api.die("无法从 %s/latest-stable 解析 Alpine 最新稳定版（网络不可用？）" % api.ALPINE_CDN)
        versions.append(latest)

    targets = []
    for version in versions:
        series = ".".join(version.split(".")[:2])
        aliases = [series]
        if version == latest:
            aliases.append("latest")
        targets.append(make_target(_NAME, _MINIROOTFS, version, builder, True, aliases))
    return targets


def arches_for(suite, modern):
    return api.alpine_official_arches(suite)


SPEC = Spec(
    name=_NAME,
    order=40,
    variants=VARIANTS,
    enumerate=enumerate_targets,
    arches_for=arches_for,
    builders=(),          # 变体固定了 builder（official），不参与 --builder
    family="apk",
)
