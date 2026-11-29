"""deepin：只有 mmdebstrap 版（debootstrap 的套件脚本里没有 deepin 的代号）。

没有 latest/lts：官方只有一条发布线，套件代号本身就是版本。
"""

from .. import api
from ..api import Spec, Variant, make_target

_NAME = "deepin"
_ROOTFS = Variant(
    name="rootfs",
    kind="rootfs",
    script="scripts/deepin-mmdebstrap.sh",
    builder="mmdebstrap",
    default=True,
)

VARIANTS = (_ROOTFS,)

# 仓库路径与套件名不是一一对应（/beige 下同时有 beige 与 crimson，apricot 在 /deepin 下）
REPOS = {
    "apricot": "https://community-packages.deepin.com/deepin",   # 20.x
    "beige": "https://community-packages.deepin.com/beige",      # 23
    "crimson": "https://community-packages.deepin.com/beige",    # 25
}


# 声明了但仓库里实际不可构建的架构（套件 → 架构集合），原因见 arches_for。
ARCH_EXCLUDE = {
    "beige": ("i386",),   # main/binary-i386 缺 dpkg
}


def release_sources(suite):
    root = REPOS.get(suite)
    return ["%s/dists/%s/Release" % (root, suite)] if root else []


def enumerate_targets(builder, suite_tokens):
    return [make_target(_NAME, _ROOTFS, suite, builder, True)
            for suite in api.shell_suites(_ROOTFS.script)]


def arches_for(suite, modern):
    arches = api.release_arches(_NAME, suite, modern)
    # 官方 Release 声明了某架构，不代表索引真能用。beige(23) 的 main/binary-i386/Packages
    # 里没有 dpkg（essential），mmdebstrap 必然报 "Unable to satisfy dependencies"，
    # 这不是本项目能补的，计划阶段就排除，免得每次构建都在这一步整 job 失败。
    drop = ARCH_EXCLUDE.get(suite, ())
    if arches and drop:
        kept = [a for a in arches if a not in drop]
        if len(kept) != len(arches):
            api.warn("deepin %s 的官方仓库缺少 %s 的可用索引，本次跳过该架构"
                     % (suite, " ".join(sorted(drop))))
        arches = kept
    return arches


SPEC = Spec(
    name=_NAME,
    order=30,
    variants=VARIANTS,
    enumerate=enumerate_targets,
    arches_for=arches_for,
    release_sources=release_sources,
    ci_packages=(),
    builders=("mmdebstrap",),   # 只有一种实现；debootstrap 的套件脚本里没有 deepin 代号
    note="固定 mmdebstrap",
)
