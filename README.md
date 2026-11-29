# Linux 发行版基础镜像

预构建的 Linux 发行版根文件系统（rootfs，Alpine 为官方 minirootfs），发布在 GitHub
Packages 的容器仓库 `ghcr.io/yingquelou/*`。所有包都是 public，可直接 `docker pull`。

每个发行版一个包，包名就是发行版名；当前覆盖 Debian、Ubuntu、deepin、Alpine，
以后新增发行版沿用同一套约定（见 [docs/extending.md](https://github.com/yingquelou/docker-images/blob/master/docs/extending.md)）。

这里只有**发行版本身**。gcc、clang、node 之类的工具链镜像由
[compiler-images](https://github.com/yingquelou/compiler-images) 在这些底座之上派生；
WSL 定制镜像在 [wsl-dockerd-rootfs](https://github.com/yingquelou/wsl-dockerd-rootfs)。

## 镜像

| 包 | 内容 | 标签 | 平台 |
| --- | --- | --- | --- |
| `ghcr.io/yingquelou/debian` | Debian 各发布套件的 rootfs | `<suite>`、`latest`、`lts` | 该套件官方可用架构（见下） |
| `ghcr.io/yingquelou/ubuntu` | Ubuntu 各发布套件的 rootfs | `<suite>`、`latest`、`lts` | 该套件官方可用架构（见下） |
| `ghcr.io/yingquelou/deepin` | deepin 各套件的 rootfs（crimson / beige / apricot） | `<suite>` | 该套件官方可用架构（见下） |
| `ghcr.io/yingquelou/alpine` | Alpine 官方 minirootfs | `<version>`、`<major.minor>`、`latest` | 官方全部架构 |

每个套件/版本只发布**一个多架构标签**，架构是索引里的 platform 条目，不存在
`<suite>-amd64`、`<suite>-i386`、`<version>-<arch>` 这类逐架构标签。

## 标签语义

- **`<suite>`**：套件代号，如 `debian:trixie`、`ubuntu:noble`、`deepin:crimson`。
  一个标签对应一个包含该套件全部已构建架构的索引。
- **`latest`**：官方最新稳定版。Debian 取 `dists/stable` 的套件（当前 `trixie`）；
  Ubuntu 取 `meta-release` 中 `Supported: 1` 的最高版本（当前 `resolute`）。
- **`lts`**：官方仍在维护的 LTS。Debian 取 `dists/oldstable`（当前 `bookworm`）；
  Ubuntu 取 `meta-release-lts` 中 `Supported: 1` 的最高版本。
- **`alpine:<version>`** 是完整补丁版本（如 `3.24.4`），**`alpine:<major.minor>`**（如 `3.24`）
  指向该系列最新补丁，**`alpine:latest`** 指向官方最新稳定版；Alpine 没有 LTS。
- `latest` / `lts` 每次发布时从官方元数据动态解析；若目标版本本次没有构建，标签不会移动。

## 架构覆盖

| 发行版 | 架构 |
| --- | --- |
| Debian trixie | amd64、arm64、armel、armhf、i386、ppc64el、riscv64、s390x |
| Debian bookworm | 上述 + mips64el、mipsel |
| Debian bullseye | amd64、arm64、armhf、i386 |
| Debian buster…potato | amd64、i386 |
| Debian buzz…slink | i386 |
| Ubuntu trusty | amd64、arm64、armhf、i386、powerpc、ppc64el |
| Ubuntu xenial | 上述 + s390x |
| Ubuntu bionic | amd64、arm64、armhf、i386、ppc64el、s390x |
| Ubuntu focal 及之后 | amd64、arm64、armhf、i386、ppc64el、riscv64、s390x |
| Ubuntu 其他归档套件 | amd64、i386 |
| deepin crimson | i386、amd64、arm64、riscv64、loong64 |
| deepin beige | amd64、arm64、riscv64、loong64（官方 i386 索引缺 `dpkg`，不可构建） |
| deepin apricot | amd64、i386 |
| Alpine | x86_64、x86、aarch64、armhf、armv7、ppc64le、s390x、riscv64、loongarch64 |

平台名：`x86_64→linux/amd64`、`x86→linux/386`、`aarch64→linux/arm64`、
`armhf→linux/arm/v6`、`armv7→linux/arm/v7`，其余同名；Debian 的 armel 为 `linux/arm/v5`，
ppc64el 为 `linux/ppc64le`。

## 拉取与运行

```bash
# Debian / Ubuntu rootfs（CMD 为 bash）
docker pull ghcr.io/yingquelou/debian:bookworm
docker run --rm -it ghcr.io/yingquelou/debian:bookworm bash

# 指定架构
docker pull --platform linux/arm64 ghcr.io/yingquelou/ubuntu:noble

# Alpine（CMD 为 sh），apk 可直接使用
docker run --rm -it ghcr.io/yingquelou/alpine:3.24.4 sh

# deepin（CMD 为 bash）；Docker Hub 的 linuxdeepin/deepin 只有 amd64，这里按官方仓库
# 提供的 i386/amd64/arm64/riscv64/loong64 发布多架构索引
docker pull ghcr.io/yingquelou/deepin:crimson
docker run --rm -it --platform linux/arm64 ghcr.io/yingquelou/deepin:crimson bash
```

镜像内 `apt` / `dpkg`、`apk` 均完整可用：构建阶段只清理缓存、文档和语言包，
不删除 `/var/lib/dpkg`、`/etc/apt/sources.list*`、`/lib/apk/db` 或 `/etc/apk/repositories`。

## 注意事项

- Debian buzz…slink 早于 apt 的诞生，只保留 dpkg 状态库，无法要求 apt 可用。
- Ubuntu warty / hoary 的 i386 靠模拟运行，构建很慢，但可用。
- deepin 没有 `latest` / `lts` 别名：官方只有一条发布线，套件代号本身就是版本
  （`crimson` = 25、`beige` = 23、`apricot` = 20.x）。
- deepin 的源默认不做签名校验（`[trusted=yes]`）：官方没有稳定的 keyring 分发路径，
  传输仍有 TLS；需要校验时用 `DEEPIN_KEYRING` 指定本地 gpg。

## 维护者

构建与发布只有一个手动入口 `.github/workflows/images.yml`，push 不会自动发包；范围由四元组
`distro-suite-arch-variant` 控制（只重建单个架构时，标签上其余架构由增量合并保留）。

| 文档 | 内容 |
| --- | --- |
| [docs/build.md](https://github.com/yingquelou/docker-images/blob/master/docs/build.md) | 构建脚本、瘦身与包管理保证 |
| [docs/extending.md](https://github.com/yingquelou/docker-images/blob/master/docs/extending.md) | 新增发行版 / 变体 |
| [docs/ci.md](https://github.com/yingquelou/docker-images/blob/master/docs/ci.md) | Actions 矩阵、架构解析、发布机制 |
| [docs/operations.md](https://github.com/yingquelou/docker-images/blob/master/docs/operations.md) | 权限、手动运行、核对、排障、注册表回收 |
| [docs/derivatives.md](https://github.com/yingquelou/docker-images/blob/master/docs/derivatives.md) | 三层分工与下游如何消费清单 |
