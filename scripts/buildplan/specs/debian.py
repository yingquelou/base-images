"""Debian：主线套件走 debootstrap/mmdebstrap，归档套件（buzz…slink）走独立构建器。

新增 Debian 变体时只改这个文件的 VARIANTS；新增发行版请另建文件（见 docs/extending.md）。
"""

from .. import api
from ..api import Spec, Variant, make_target

_NAME = "debian"
_MAIN = Variant(
    name="rootfs",
    kind="rootfs",
    script="scripts/debian-{builder}.sh",
    default=True,
)
# 远古套件由 debian-ancient.py 负责，与 --builder 无关，官方只剩 i386
_ANCIENT = Variant(
    name="rootfs",
    kind="ancient",
    script="scripts/debian-ancient.py",
    builder="ancient",
    fixed_arches=("i386",),
)

VARIANTS = (_MAIN, _ANCIENT)


def enumerate_targets(builder, suite_tokens):
    script = _MAIN.script.format(builder=builder)
    modern = set(api.shell_suites(script, modern=True))
    targets = [make_target(_NAME, _MAIN, suite, builder, suite in modern)
               for suite in api.shell_suites(script)]
    targets += [make_target(_NAME, _ANCIENT, suite, builder, False)
                for suite in api.ancient_suites(_ANCIENT.script)]
    return targets


def arches_for(suite, modern):
    return api.release_arches(_NAME, suite, modern)


RELEASE_URLS = ["https://deb.debian.org/debian/dists/{suite}/Release"]


def release_sources(suite):
    return [url.format(suite=suite) for url in RELEASE_URLS]


def promote(built):
    stable = api.fetch_text("https://deb.debian.org/debian/dists/stable/Release",
                            api.parse_codename)
    oldstable = api.fetch_text("https://deb.debian.org/debian/dists/oldstable/Release",
                               api.parse_codename)
    latest = ["%s:%s" % (_NAME, stable)] if stable and (_NAME, stable) in built else []
    lts = ["%s:%s" % (_NAME, oldstable)] if oldstable and (_NAME, oldstable) in built else []
    return latest, lts


SPEC = Spec(
    name=_NAME,
    order=10,
    variants=VARIANTS,
    enumerate=enumerate_targets,
    arches_for=arches_for,
    promote=promote,
    release_sources=release_sources,
    ci_packages=("debian-archive-keyring",),
)
