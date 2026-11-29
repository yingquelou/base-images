# 构建与本地发布

本仓库有两条构建线：Debian / Ubuntu / deepin 的 rootfs 由 debootstrap 或 mmdebstrap 生成；
Alpine 直接使用官方 minirootfs。产物统一发布为 OCI 多架构索引。

## 脚本

| 脚本 | 用途 |
| --- | --- |
| `scripts/build-plan.py` | 四元组解析的 CLI：输出构建计划、Actions 矩阵与下游清单 |
| `scripts/buildplan/` | 解析层：`engine.py` 通用逻辑 + `specs/<distro>.py` 一发行版一文件（见 [extending.md](extending.md)） |
| `scripts/debian-debootstrap.sh` | Debian 主线套件（trixie / bookworm / bullseye）的 rootfs |
| `scripts/debian-mmdebstrap.sh` | Debian 主线套件的 mmdebstrap 版本 |
| `scripts/debian-ancient.py` | Debian 归档套件（buster 及更早，含 buzz…slink），只构建 i386 |
| `scripts/ubuntu-debootstrap.sh` | Ubuntu 套件（含归档套件）的 rootfs |
| `scripts/ubuntu-mmdebstrap.sh` | Ubuntu 主线套件的 mmdebstrap 版本 |
| `scripts/deepin-mmdebstrap.sh` | deepin 套件（crimson / beige / apricot）的 rootfs |
| `scripts/publish-rootfs.sh` | 把 rootfs tarball 合成多架构索引并推送到 GHCR |
| `scripts/oci-rootfs-layout.py` | 生成 OCI image layout（层就是原始 tarball；`--merge` 支持增量合并） |
| `scripts/publish-alpine-image.sh` | 下载官方 minirootfs，合成为一个多架构索引并推送 |
| `scripts/suite-arches.py` | 从发行版 spec 声明的 Release 源解析每个套件实际可用的架构 |

## 本地构建

```bash
# 只构建 rootfs（产物在 ./debian、./ubuntu、./deepin，日志在同级 logs/）
ONLY="trixie buster" ARCHES="amd64 i386" bash scripts/debian-debootstrap.sh
ONLY="noble jammy"   ARCHES="amd64 i386" bash scripts/ubuntu-debootstrap.sh
ONLY="crimson"       ARCHES="amd64 arm64" bash scripts/deepin-mmdebstrap.sh

# Debian 归档套件（i386）
sudo env ONLY="buster" ARCHES="i386" python3 scripts/debian-ancient.py

# Alpine 基础镜像（默认官方最新稳定版 + 全部官方架构）
scripts/publish-alpine-image.sh
```

构建脚本支持 `ONLY`（套件过滤）、`ARCHES`（架构过滤）、`LIST_SUITES=1` / `--list-suites`
（只打印套件清单，供 CI 生成矩阵）、`LIST_MODERN=1`（只打印主线套件）。

deepin 只有 mmdebstrap 版：debootstrap 的套件脚本按代号索引，而 `crimson` / `bartholomea`
在 Debian 的脚本表里是 PureOS / Tanglu 的代号，与 deepin 无关，伪造副本会随 debootstrap
版本漂移。deepin 的仓库路径与套件名也不是一一对应（`/beige` 下同时有 `beige` 与
`crimson`，`apricot` 在 `/deepin` 下），脚本里显式列了映射，可用
`DEEPIN_MIRROR_<SUITE>` 覆盖。默认不校验签名（deepin 没有稳定的 keyring 分发路径，
源用 `[trusted=yes]`，传输仍有 TLS）；需要校验时用 `DEEPIN_KEYRING=/path/x.gpg`。

## 构建范围预览

CI 里由 `scripts/build-plan.py` 决定构建哪几个四元组；本地可以先用它预览，不跑任何构建：

```bash
python3 scripts/build-plan.py --distro debian --suite bookworm --arch arm64
python3 scripts/build-plan.py --suite "noble jammy" --arch i386 --variant rootfs
python3 scripts/build-plan.py --distro alpine            # 官方最新稳定版的 minirootfs
```

它读的是构建脚本自己的套件清单和官方发布源的架构，所以预览结果与 Actions 完全一致；
范围超过 20 个任务时会直接拒绝，需要 `--confirm`。在 Windows 上本地调试时系统 `bash`
可能是 WSL 启动器，可用 `BUILD_PLAN_BASH` 指向 Git Bash。

## 发布

```bash
docker login ghcr.io
scripts/publish-rootfs.sh all --dir debian --latest debian:trixie --lts debian:bookworm
scripts/publish-rootfs.sh all --dir ubuntu --latest ubuntu:resolute --lts ubuntu:resolute
scripts/publish-rootfs.sh all --dir deepin            # deepin 没有 latest/lts 别名
DRY_RUN=1 scripts/publish-rootfs.sh all --dir debian   # 只预览命令

# 只重建了部分架构：先把已发布索引合并回来再推，避免标签丢平台
scripts/publish-rootfs.sh push --dir debian --reuse-existing
scripts/publish-alpine-image.sh --arches x86_64 --reuse-existing
```

发布逻辑：

1. 按 `distro + suite` 分组 tarball，用 `oci-rootfs-layout.py` 生成一个 OCI image layout：
   层是原始压缩 tarball，`config.Cmd` 为 `["/bin/sh","-c","bash"]`（Alpine 为 `sh`）。
2. `skopeo copy --all oci:<layout>:<tag> docker://…` 推送。子清单以 digest 形式上传，仓库里只出现
   一个 `<suite>` / `<version>` 标签，不产生 `<suite>-<arch>` 临时标签。
3. `--reuse-existing` 时先用 `skopeo copy --all` 把已发布索引拉回布局，再由 `--merge` 只替换
   本次重建的平台，其余架构原样保留后整体推送。
4. `latest` / `lts` / `<major.minor>` 用 `skopeo copy --all` 从目标标签复制，digest 不变。
5. GHCR 推送带 3 次指数退避重试。

## 体积与包管理器

rootfs 构建阶段只清理缓存、文档、语言包和临时文件，保证包管理器可直接使用：

- `debootstrap` 版通过 `tar -X exclude.txt` 去掉 `var/cache/apt/archives`、`var/lib/apt/lists`、
  `var/cache/debconf`、`/usr/share/{doc,man,info,groff,locale,i18n/locales}`、日志与
  `machine-id`；**不删** `/var/lib/dpkg`、`/etc/apt/sources.list*`、`extended_states`。
  `apt update` 会按 sources 重新拉取索引，安装/升级/卸载不受影响。
- `mmdebstrap` 版使用 dpkg 的 `path-exclude/path-include`（保留 man1-9 与 copyright /
  changelog），apt 的数据库与源配置完整保留。
- Alpine 使用官方 minirootfs，`apk` 与 `/lib/apk/db`、`/etc/apk/repositories` 原样保留。
- Debian 远古套件（buzz/rex/bo/hamm/slink）年代早于 apt，只保留 dpkg 状态库，无法要求 apt 可用，
  这是历史产物本身的限制。

## 跨架构

- 非本机架构通过 qemu-user binfmt 模拟；CI 里由 `docker/setup-qemu-action` 与
  `qemu-user-binfmt` 提供。
- Ubuntu 非 amd64/i386 架构走 `ports.ubuntu.com`（可用 `UBUNTU_PORTS_MIRROR` 覆盖）。
- deepin 的架构由 `community-packages.deepin.com` 的 Release 决定（crimson/beige 为
  `i386 amd64 arm64 riscv64 loong64`，apricot 只有 `amd64 i386`）；riscv64/loong64 需要
  qemu-user 对应的静态二进制，CI 的 `qemu-user-binfmt` 已包含。
- **beige 的 i386 只声明不可用**：Release 写着 i386，但 `main/binary-i386/Packages` 里
  没有 `dpkg`（amd64 有 `1.22.6deepin3`），mmdebstrap 会在依赖求解阶段报
  `Unable to satisfy dependencies` 并整 job 失败。deepin spec 里的 `ARCH_EXCLUDE`
  把这条排除在计划之外，所以 `deepin:beige` 只有 4 个架构。
  核对方法：`curl .../beige/dists/beige/main/binary-i386/Packages | grep ^Package:\ dpkg`。
- deepin 站点不支持 `HEAD` 请求（返回 404），探测架构必须用 `GET`；`suite-arches.py` 与
  构建脚本都按这个约定写。
- 现代套件的 i386 在 amd64 runner 上由内核 IA32 兼容直接原生执行，**不需要** `qemu-i386`
  （deepin crimson 的 i386 就是这样构建成功的：mmdebstrap 不视为跨架构）。
- warty / hoary 的 i386 是 2004–2005 年的 glibc，在新内核上会触发 ld.so 断言；Ubuntu 26.04 的
  qemu-user 不再带 i386 目标，CI 会临时下载 Debian bookworm 的 `qemu-i386-static` 并注册 binfmt，
  构建完成后撤销。这两个套件的 i386 因此明显慢于其他架构。
