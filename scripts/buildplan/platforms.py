"""发行版架构名 → OCI 平台串。

同一台架构在不同发行版里名字不一样（`amd64` / `x86_64`、`arm64` / `aarch64`、
`armhf` 在 Alpine 是 ARMv6 而 Debian 是 ARMv7），而 OCI 索引里只认平台串。
这张表是唯一定义处：

- `oci-rootfs-layout.py` 用它给每个架构写清单；
- `build-plan.py --manifest` 用它把平台串交给下游仓库，下游不用再猜。

未知架构按原名当平台架构放行（远古套件里的 alpha/hppa/m68k 之类），
这样新架构不会因为表里没登记而构建失败。
"""

# 架构名 → (os, 平台架构, variant)
PLATFORMS = {
    "amd64": ("linux", "amd64", ""),
    "x86_64": ("linux", "amd64", ""),
    "i386": ("linux", "386", ""),
    # 决策 E：新构建的 x86 统一用标准 linux/386，旧的 alpine:3.24.2-x86 保持原样
    "x86": ("linux", "386", ""),
    "arm64": ("linux", "arm64", ""),
    "aarch64": ("linux", "arm64", ""),
    # Debian/Ubuntu 的 armhf 是 ARMv7 硬浮点；Alpine 的 armhf 是 ARMv6（见 platform_for）
    "armhf": ("linux", "arm", "v7"),
    "armv7": ("linux", "arm", "v7"),
    "armel": ("linux", "arm", "v5"),
    "arm": ("linux", "arm", "v5"),
    "mips": ("linux", "mips", ""),
    "mipsel": ("linux", "mipsle", ""),
    "mips64el": ("linux", "mips64le", ""),
    "powerpc": ("linux", "ppc", ""),
    "ppc64": ("linux", "ppc64", ""),
    "ppc64el": ("linux", "ppc64le", ""),
    "ppc64le": ("linux", "ppc64le", ""),
    "s390": ("linux", "s390", ""),
    "s390x": ("linux", "s390x", ""),
    "riscv64": ("linux", "riscv64", ""),
    "alpha": ("linux", "alpha", ""),
    "hppa": ("linux", "parisc", ""),
    "m68k": ("linux", "m68k", ""),
    "sh4": ("linux", "sh", ""),
    "sparc": ("linux", "sparc", ""),
    "sparc64": ("linux", "sparc64", ""),
    "ia64": ("linux", "ia64", ""),
    "loong64": ("linux", "loong64", ""),
    "loongarch64": ("linux", "loongarch64", ""),
    "x32": ("linux", "amd64", "x32"),
}

# Alpine 官方 armhf 目标是 ARMv6，与 Debian/Ubuntu 的 armhf（ARMv7）不同
ALPINE_PLATFORMS = {
    "armhf": ("linux", "arm", "v6"),
}


def platform_for(arch, distro=""):
    """(os, 平台架构, variant)；发行版的特殊叫法优先。"""
    if distro == "alpine" and arch in ALPINE_PLATFORMS:
        return ALPINE_PLATFORMS[arch]
    return PLATFORMS.get(arch, ("linux", arch, ""))


def platform_string(arch, distro=""):
    """`linux/arm/v6` 这样的完整平台串（没有 variant 时是 `linux/amd64`）。"""
    os_name, oci_arch, variant = platform_for(arch, distro)
    return "/".join(part for part in (os_name, oci_arch, variant) if part)


__all__ = ["PLATFORMS", "ALPINE_PLATFORMS", "platform_for", "platform_string"]
