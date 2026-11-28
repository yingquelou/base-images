#!/usr/bin/env python3
"""生成一个新发行版的骨架：一个 spec + 一个构建脚本。

四元组的扩展成本主要在两处“格式约定”上，这个脚本把它们变成模板：

    python3 scripts/new-distro.py --name rocky --builder mmdebstrap \
        --release-url https://dl.rockylinux.org/pub/rocky/{suite}/Release

生成后：

    python3 scripts/build-plan.py --list-distros     # 应该能看到新发行版
    python3 scripts/build-plan.py --doctor           # 自检（脚本/套件/架构）
    $EDITOR scripts/buildplan/specs/rocky.py         # 填套件清单、构建命令

已存在同名 spec 时拒绝覆盖（要重来就先删文件或加 --force）。
"""

import argparse
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPECS = os.path.join(ROOT, "scripts", "buildplan", "specs")
NAME_RE = re.compile(r"^[a-z][a-z0-9]*$")

SPEC_TEMPLATE = '''"""{name}：{builder} 生成的 rootfs。

由 scripts/new-distro.py 生成。下面的套件清单与 Release 地址要按官方实际发布改。
"""

from .. import api
from ..api import Spec, Variant, make_target

_NAME = "{name}"
_ROOTFS = Variant(
    name="rootfs",
    kind="rootfs",
    script="scripts/{name}-{builder}.sh",
    builder="{builder}",
    default=True,
)

VARIANTS = (_ROOTFS,)

# 官方 Release 地址（suite-arches.py 从这里读 Architectures）
RELEASE_URLS = ["{release_url}"]


def release_sources(suite):
    return [url.format(suite=suite) for url in RELEASE_URLS]


def enumerate_targets(builder, suite_tokens):
    return [make_target(_NAME, _ROOTFS, suite, builder, True)
            for suite in api.shell_suites(_ROOTFS.script)]


def arches_for(suite, modern):
    return api.release_arches(_NAME, suite, modern)


SPEC = Spec(
    name=_NAME,
    order={order},
    variants=VARIANTS,
    enumerate=enumerate_targets,
    arches_for=arches_for,
    release_sources=release_sources,
    builders=("{builder}",),
    ci_packages=(),
)
'''

SCRIPT_TEMPLATE = '''#!/bin/bash
# {name} 根文件系统构建脚本（{builder} 版）
#
# 由 scripts/new-distro.py 生成。必须满足的约定（CI 依赖它们，不要改）：
#   LIST_SUITES=1 bash {script}   只打印套件清单（新 → 旧），离线可执行
#   LIST_MODERN=1 ...             只打印仍在维护的套件（与全集相同也可以）
#   ONLY="a b" ARCHES="amd64"     只构建指定套件/架构
#   产物                          ./{name}/{name}-<suite>-<arch>-rootfs.tar.gz
#   日志                          ./{name}/logs/<suite>-<arch>.log
#
# TODO: 补 build_rootfs()（真正的引导命令），并核对下面的套件清单与仓库地址。

set -u

if [ "${{BASH_SOURCE[0]}}" != "$0" ]; then
    printf '请不要用 source/. 运行本脚本，请用： bash %s\\n' "$0" >&2
    exit 1
fi

prev_dir=$(pwd)

# ---------- 套件清单（新 → 旧） ----------
release="stable"

if [ "${{LIST_SUITES:-0}}" = "1" ]; then
    printf '%s\\n' $release
    exit 0
fi
if [ "${{LIST_MODERN:-0}}" = "1" ]; then
    printf '%s\\n' $release
    exit 0
fi

log()  {{ printf '[%s] %s\\n' "$(date +%H:%M:%S)" "$*"; }}
warn() {{ printf '[%s] WARN: %s\\n' "$(date +%H:%M:%S)" "$*" >&2; }}

# build_rootfs <suite> <arch> <目标目录>
build_rootfs() {{
    local suite=$1 arch=$2 dest=$3
    # TODO: 换成真正的构建命令，例如
    #   mmdebstrap --variant=minbase --arch="$arch" "$suite" "$dest" "deb $REPO $suite main"
    # 构建完 dest 里应该是完整可 chroot 的 rootfs。
    printf 'TODO: {name} 的构建命令还没实现（suite=%s arch=%s）\\n' "$suite" "$arch" >&2
    return 1
}}

# 产物校验：>=1MiB、能列出成员、有 ./etc/、/bin/sh 或 usr/bin/sh 存在
verify_rootfs_tar() {{
    local f=$1 list
    [ -f "$f" ] || return 1
    [ "$(wc -c < "$f")" -ge 1048576 ] || return 1
    list=$(tar -tf "$f" 2>/dev/null) || return 1
    [ -n "$list" ] || return 1
    printf '%s\\n' "$list" | grep -qE '^(\\./)?etc/' || return 1
    if printf '%s\\n' "$list" | grep -qE '^(\\./)?bin/sh$'; then
        return 0
    fi
    printf '%s\\n' "$list" | grep -qE '^(\\./)?bin$' || return 1
    printf '%s\\n' "$list" | grep -qE '^(\\./)?usr/bin/sh$' || return 1
    return 0
}}

out_dir="${{prev_dir}}/{name}"
log_dir="${{out_dir}}/logs"
mkdir -p "$log_dir"

only="${{ONLY:-$release}}"
arches="${{ARCHES:-amd64}}"

ok=0 fail=0 failed=""
for suite in $only; do
    case " $release " in
        *" $suite "*) ;;
        *) warn "跳过未知套件：$suite"; continue ;;
    esac
    for arch in $arches; do
        out="{name}-${{suite}}-${{arch}}-rootfs.tar.gz"
        log "{name} $suite/$arch → ${{out_dir}}/$out"
        workdir=$(mktemp -d)
        if build_rootfs "$suite" "$arch" "$workdir/rootfs" \\
                >"$log_dir/$suite-$arch.log" 2>&1 \\
           && tar -czf "$out_dir/$out" -C "$workdir/rootfs" . >>"$log_dir/$suite-$arch.log" 2>&1 \\
           && verify_rootfs_tar "$out_dir/$out"; then
            ok=$((ok + 1))
        else
            fail=$((fail + 1))
            failed="$failed $suite/$arch"
            warn "$suite/$arch 构建失败，日志：$log_dir/$suite-$arch.log"
        fi
        rm -rf "$workdir"
    done
done

log "{name}：成功 $ok，失败 $fail${{failed:+（$failed ）}}"
[ "$fail" -eq 0 ]
'''


def main(argv):
    parser = argparse.ArgumentParser(description="生成新发行版的 spec 与构建脚本骨架")
    parser.add_argument("--name", required=True, help="发行版名（小写字母/数字，会成为镜像名）")
    parser.add_argument("--builder", default="mmdebstrap",
                        help="构建器名字（脚本名会变成 scripts/<name>-<builder>.sh）")
    parser.add_argument("--release-url", default="https://example.org/dists/{suite}/Release",
                        help="官方 Release 地址模板，支持 {suite} 占位")
    parser.add_argument("--order", type=int, default=100, help="计划表排序权重")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的文件")
    args = parser.parse_args(argv)

    if not NAME_RE.match(args.name):
        parser.error("--name 只能是小写字母开头的字母/数字（镜像名的一部分，不能带 -）")

    spec_path = os.path.join(SPECS, "%s.py" % args.name)
    script_name = "scripts/%s-%s.sh" % (args.name, args.builder)
    script_path = os.path.join(ROOT, script_name)
    for path in (spec_path, script_path):
        if os.path.exists(path) and not args.force:
            print("已存在，拒绝覆盖：%s（确认要重写时加 --force）" % path, file=sys.stderr)
            return 1

    with open(spec_path, "w", encoding="utf-8") as handle:
        handle.write(SPEC_TEMPLATE.format(name=args.name, builder=args.builder,
                                          release_url=args.release_url, order=args.order))
    with open(script_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(SCRIPT_TEMPLATE.format(name=args.name, builder=args.builder,
                                            script=script_name))
    os.chmod(script_path, 0o755)

    print("已生成：")
    print("  %s" % os.path.relpath(spec_path, ROOT))
    print("  %s" % script_name)
    print()
    print("下一步：")
    print("  1. 改 %s 里的套件清单/Release 地址，补 %s 的 build_rootfs()"
          % (os.path.relpath(spec_path, ROOT), script_name))
    print("  2. python3 scripts/build-plan.py --list-distros")
    print("  3. python3 scripts/build-plan.py --doctor")
    print("  4. python3 scripts/build-plan.py --distro %s --suite <suite> --arch amd64"
          % args.name)
    print("  5. DRY_RUN=1 scripts/publish-rootfs.sh push --dir %s" % args.name)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
