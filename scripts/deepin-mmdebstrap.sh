#!/bin/bash
# deepin 根文件系统构建脚本（mmdebstrap 版）
#
# 仓库（suite 与仓库路径不是一一对应，见下）：
#   crimson   25    https://community-packages.deepin.com/beige
#   beige     23    https://community-packages.deepin.com/beige
#   apricot   20.x  https://community-packages.deepin.com/deepin
#
# 产物：./deepin/deepin-<suite>-<arch>-rootfs.tar.gz
# 日志：./deepin/logs/<suite>-<arch>.log
#
# 为什么不用 debootstrap：debootstrap 的套件清单来自 /usr/share/debootstrap/scripts/<suite>，
# deepin 的三个代号没有一个在 Debian 的脚本里（crimson/bartholomea 是 PureOS/Tanglu 的代号，
# 与 deepin 无关），只能伪造一份脚本副本；而副本里的 base 包集合、keyring 路径都是 Debian 的，
# 会随 debootstrap 版本漂移。mmdebstrap 不需要套件脚本，源完全由命令行给出，更适合非 Debian
# 发行版。
#
# 签名：deepin 没有稳定的 keyring 分发路径（只能从 pool 里翻 deepin-keyring 的 deb），
# 因此源统一用 [trusted=yes]。传输仍有 TLS 保护；想要签名校验时用 DEEPIN_KEYRING 指一个
# 本地 gpg 文件，脚本会插到 --keyring。
#
# 可选环境变量：
#   ONLY="crimson"              只构建指定套件
#   ARCHES="amd64 arm64"        只构建指定架构（默认读 Release 的 Architectures）
#   DEEPIN_KEYRING=/path/x.gpg  启用签名校验（默认关闭）
#   DEEPIN_MIRROR_<SUITE>       覆盖某个套件的仓库根（例：DEEPIN_MIRROR_CRIMSON=...）

set -u

# 别用 . 或 source 运行：本脚本会 cd、会 exit，被 source 时会把你当前 shell 搞乱
if [ "${BASH_SOURCE[0]}" != "$0" ]; then
    printf '请不要用 source/. 运行本脚本，请用： bash %s\n' "$0" >&2
    return 1 2>/dev/null || true
    exit 1
fi

prev_dir=$(pwd)

# ---------- 套件清单（新 → 旧） ----------
release="crimson beige apricot"

# 供 GitHub Actions 读取套件清单（不执行任何构建、不碰任何目录）：
#   LIST_SUITES=1 bash deepin-mmdebstrap.sh
if [ "${LIST_SUITES:-0}" = "1" ]; then
    printf '%s\n' ${release}
    exit 0
fi

# 三个套件都还在官方发布线上，LIST_MODERN 与全集一致（接口与 debian/ubuntu 脚本对齐）
if [ "${LIST_MODERN:-0}" = "1" ]; then
    printf '%s\n' ${release}
    exit 0
fi

# ---------- 依赖与路径 ----------
command -v sudo >/dev/null 2>&1 || { printf '缺少 sudo\n' >&2; exit 1; }
MMDEBSTRAP_BIN=$(command -v mmdebstrap 2>/dev/null || true)
if [ -z "$MMDEBSTRAP_BIN" ]; then
    for p in /usr/bin/mmdebstrap /usr/local/bin/mmdebstrap; do
        [ -x "$p" ] && { MMDEBSTRAP_BIN="$p"; break; }
    done
fi
[ -n "$MMDEBSTRAP_BIN" ] || { printf '找不到 mmdebstrap，请先安装：apt-get install mmdebstrap\n' >&2; exit 1; }

DEEPIN_KEYRING="${DEEPIN_KEYRING:-}"
if [ -n "$DEEPIN_KEYRING" ] && [ ! -s "$DEEPIN_KEYRING" ]; then
    printf 'DEEPIN_KEYRING 指向的密钥环不存在：%s\n' "$DEEPIN_KEYRING" >&2
    exit 1
fi

sudo -v

# ---------- 目录准备 ----------
sudo rm -rf ./deepin ~/deepin
mkdir -p ./deepin/logs ~/deepin

# ---------- 仓库与架构 ----------
repo_for() {
    local suite=$1 override
    override="DEEPIN_MIRROR_$(printf '%s' "$suite" | tr '[:lower:]' '[:upper:]')"
    eval "override=\${$override:-}"
    if [ -n "$override" ]; then
        printf '%s\n' "$override"
        return 0
    fi
    case "$suite" in
        apricot) printf '%s\n' "https://community-packages.deepin.com/deepin" ;;
        *)       printf '%s\n' "https://community-packages.deepin.com/beige" ;;
    esac
}

# 架构清单直接读官方 Release 的 Architectures（与 scripts/suite-arches.py 一致）。
# 注意 deepin 的站点不支持 HEAD（返回 404），只能用 GET。
release_arches() {
    local suite=$1 repo archs
    repo=$(repo_for "$suite")
    archs=$(curl -fsSL --max-time 60 "$repo/dists/$suite/Release" 2>/dev/null \
        | sed -n 's/^Architectures:[[:space:]]*//p' | tr -s ' ' '\n' | sed '/^$/d')
    if [ -z "$archs" ]; then
        return 1
    fi
    printf '%s\n' $archs
}

only="${ONLY:-}"
want_suite() {
    [ -z "$only" ] && return 0
    case " $only " in
        *" $1 "*) return 0 ;;
        *)        return 1 ;;
    esac
}

# ---------- 统计 ----------
ok_count=0
fail_count=0
failed_list=""
skip_list=""

log()  { printf '[%s] %s\n' "$(date +%H:%M:%S)" "$*"; }
warn() { printf '[%s] WARN: %s\n' "$(date +%H:%M:%S)" "$*" >&2; }

# 产物校验：≥1MiB、能列出成员、有 ./etc/、并且 /bin/sh 可用
verify_rootfs_tar() {
    local f=$1 list
    [ -f "$f" ] || return 1
    [ "$(wc -c < "$f")" -ge 1048576 ] || return 1
    list=$(tar -tf "$f" 2>/dev/null) || return 1
    [ -n "$list" ] || return 1
    printf '%s\n' "$list" | grep -qE '^(\./)?etc/' || return 1
    if printf '%s\n' "$list" | grep -qE '^(\./)?bin/sh$'; then
        return 0
    fi
    printf '%s\n' "$list" | grep -qE '^(\./)?bin$' || return 1
    printf '%s\n' "$list" | grep -qE '^(\./)?usr/bin/sh$' || return 1
    return 0
}

# build_suite <suite> <arch>
build_suite() {
    local suite=$1 arch=$2
    local repo out dest logfile rc=1 source_line
    repo=$(repo_for "$suite")
    out="deepin-${suite}-${arch}-rootfs.tar.gz"
    dest="${prev_dir}/deepin/${out}"
    logfile="${prev_dir}/deepin/logs/${suite}-${arch}.log"
    source_line="deb $repo $suite main commercial community"

    # 组件名不做猜测：用 Release 里声明的 Components（apricot 是 contrib/main/non-free）
    local components
    components=$(curl -fsSL --max-time 60 "$repo/dists/$suite/Release" 2>/dev/null \
        | sed -n 's/^Components:[[:space:]]*//p' | tr -s ' ' ' ' | sed 's/^ //;s/ $//')

    # deepin 没提供稳定的 keyring 分发路径：默认 [trusted=yes]（传输仍有 TLS）。
    # 给了 DEEPIN_KEYRING 才让 apt 做签名校验。
    local trust="[trusted=yes] "
    if [ -n "$DEEPIN_KEYRING" ]; then
        trust=""
    fi
    if [ -n "$components" ]; then
        source_line="deb $trust$repo $suite $components"
    else
        source_line="deb $trust$repo $suite main"
    fi

    sudo rm -f "$out"
    log "构建 deepin $suite/$arch（mmdebstrap → $repo，组件：${components:-默认}）"

    local -a key_args=()
    if [ -n "$DEEPIN_KEYRING" ]; then
        key_args+=("--keyring=$DEEPIN_KEYRING")
    fi

    # 与 debian/ubuntu 版一致的瘦身组合：保留 man[1-9] 真实页面（update-alternatives 会引用），
    # 丢掉文档、翻译、info/groff；版权与 changelog 保留。
    # mmdebstrap 自己的日志写到 .inner.log，外层重定向收集它没接管的部分（apt 的 stderr 等）。
    sudo env TMPDIR="$HOME" "$MMDEBSTRAP_BIN" \
        --variant=minbase --include=ca-certificates,curl \
        --arch="$arch" --logfile="${logfile%.log}.inner.log" \
        "${key_args[@]+"${key_args[@]}"}" \
        --dpkgopt='path-exclude=/usr/share/man/*' \
        --dpkgopt='path-include=/usr/share/man/man[1-9]/*' \
        --dpkgopt='path-exclude=/usr/share/locale/*' \
        --dpkgopt='path-include=/usr/share/locale/locale.alias' \
        --dpkgopt='path-exclude=/usr/share/doc/*' \
        --dpkgopt='path-include=/usr/share/doc/*/copyright' \
        --dpkgopt='path-include=/usr/share/doc/*/changelog.Debian.*' \
        --dpkgopt='path-exclude=/usr/share/info/*' \
        --dpkgopt='path-exclude=/usr/share/groff/*' \
        --dpkgopt='path-exclude=/usr/share/i18n/locales/*' \
        "$suite" "$out" "$source_line" >>"$logfile" 2>&1
    rc=$?

    if [ "$rc" = 0 ] && verify_rootfs_tar "$out" && cp -f "$out" "${prev_dir}/deepin/"; then
        log "✓ $suite/$arch 完成：$out（$(wc -c < "$dest") 字节）"
        ok_count=$((ok_count + 1))
        return 0
    fi

    # 常见的“该架构在索引里其实没有”：deepin 的 Release 与 Packages 偶尔不同步
    if grep -qE "Couldn't find any package|Unable to locate|no entry for main/binary-$arch" \
            "$logfile" 2>/dev/null; then
        log "⊘ $suite/$arch 跳过：仓库里没有该架构的可用索引"
        skip_list="$skip_list $suite/$arch"
        sudo rm -f "$out"
        return 0
    fi

    rm -f "$dest" 2>/dev/null || true
    sudo rm -f "$out"
    warn "✗ $suite/$arch 失败（日志：$logfile）"
    fail_count=$((fail_count + 1))
    failed_list="$failed_list $suite/$arch"
    return 1
}

pushd ~/deepin >/dev/null || exit 1

for suite in ${release}; do
    want_suite "$suite" || continue

    if [ -n "${ARCHES:-}" ]; then
        arch_list=$ARCHES
    else
        arch_list=$(release_arches "$suite") || {
            warn "无法从 $suite 的 Release 解析架构，跳过（可用 ARCHES 显式指定）"
            skip_list="$skip_list $suite"
            continue
        }
    fi

    for arch in $arch_list; do
        build_suite "$suite" "$arch"
    done
done

popd >/dev/null 2>&1 || true

log "产物目录：${prev_dir}/deepin（日志：${prev_dir}/deepin/logs）"
log "成功 $ok_count 个，失败 $fail_count 个"
if [ -n "$failed_list" ]; then
    log "失败清单：$failed_list"
fi
if [ -n "$skip_list" ]; then
    log "跳过：$skip_list"
fi

if [ "$fail_count" -gt 0 ]; then
    exit 1
fi
exit 0
