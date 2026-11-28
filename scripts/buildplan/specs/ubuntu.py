"""Ubuntu：主线与归档套件都由同一个 debootstrap/mmdebstrap 脚本覆盖。"""

from .. import api
from ..api import Spec, Variant, make_target

_NAME = "ubuntu"
_ROOTFS = Variant(
    name="rootfs",
    kind="rootfs",
    script="scripts/ubuntu-{builder}.sh",
    default=True,
)

VARIANTS = (_ROOTFS,)


def enumerate_targets(builder, suite_tokens):
    script = _ROOTFS.script.format(builder=builder)
    modern = set(api.shell_suites(script, modern=True))
    return [make_target(_NAME, _ROOTFS, suite, builder, suite in modern)
            for suite in api.shell_suites(script)]


def arches_for(suite, modern):
    return api.release_arches(_NAME, suite, modern)


RELEASE_URLS = ["https://archive.ubuntu.com/ubuntu/dists/{suite}/Release",
               "https://ports.ubuntu.com/ubuntu-ports/dists/{suite}/Release"]


def release_sources(suite):
    return [url.format(suite=suite) for url in RELEASE_URLS]


def promote(built):
    latest = api.fetch_text("https://changelogs.ubuntu.com/meta-release",
                            api.parse_newest_supported)
    lts = api.fetch_text("https://changelogs.ubuntu.com/meta-release-lts",
                         api.parse_newest_supported)
    return (["%s:%s" % (_NAME, latest)] if latest and (_NAME, latest) in built else [],
            ["%s:%s" % (_NAME, lts)] if lts and (_NAME, lts) in built else [])


SPEC = Spec(
    name=_NAME,
    order=20,
    variants=VARIANTS,
    enumerate=enumerate_targets,
    arches_for=arches_for,
    promote=promote,
    release_sources=release_sources,
    ci_packages=("ubuntu-keyring",),
)
