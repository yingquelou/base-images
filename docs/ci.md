# CI 与发布流程

只有一个工作流 `.github/workflows/images.yml`，**只手动触发**（`workflow_dispatch`）。
push 到 master 不再自动构建或发布任何镜像。

## 控制单位：四元组

仓库只管理“基本镜像 / Linux 分发本身”，python、gcc 这类基于基本镜像的派生变体不在
范围内（边界与下游契约见 [derivatives.md](derivatives.md)）。一次运行的构建范围由四元组决定：

```
<distro>-<suite/version>-<arch>-<variant>
```

四个输入从后往前依次留空，范围逐级放大：

| distro | suite | arch | variant | 实际构建 |
| --- | --- | --- | --- | --- |
| `debian` | `bookworm` | `arm64` | `rootfs` | 单个四元组：1 个架构 |
| `debian` | `bookworm` | `arm64` | — | 该套件该架构的全部变体 |
| `debian` | `bookworm` | — | — | 该套件的全部官方架构 |
| `debian` | — | — | — | Debian 全部套件 |
| — | — | — | — | 全量（65 个 rootfs 套件 + Alpine），必须勾 `confirm` |

变体当前取值：`rootfs`（Debian / Ubuntu / deepin）、`minirootfs`（Alpine 官方 minirootfs）。`builder`（debootstrap /
mmdebstrap）不是四元组的一维，它只是 `rootfs` 变体的两种实现（deepin 固定 mmdebstrap）。

派生变体（`gcc`、`python` 等）不在这里构建：传进 `--variant` 会明确报错并指向
`docs/derivatives.md`，不会被当成“写错的变体名”。

## 输入

| 输入 | 说明 |
| --- | --- |
| `distro` | 留空=全部；取值见 `python3 scripts/build-plan.py --list-distros`（当前是 Debian / Ubuntu / deepin / Alpine） |
| `suite` | 套件或版本，可写 `bookworm`、`ubuntu:noble`、`deepin:crimson`、`alpine:3.24.4`、`alpine:3.24`（系列→最新补丁）；留空=该发行版全集，Alpine 留空=官方最新稳定版。点名就只构建点名的版本，范围不隐式放大（Alpine 也不会顺手带上 latest） |
| `arch` | 架构名，留空=官方该套件的全部架构 |
| `variant` | `rootfs` / `minirootfs`，留空=全部 |
| `builder` | `debootstrap` / `mmdebstrap`，只影响 rootfs 变体的实现 |
| `reuse` | `auto`（默认，只在只重建部分架构时合并已发布索引）/ `always` / `never`（整体覆盖，标签上其余平台会消失，仅用于救急） |
| `publish` | 关掉时只构建、上传日志，不推注册表 |
| `confirm` | 计划超过护栏（默认 20 个任务）时必须勾选 |

## 范围解析：`scripts/buildplan/`

工作流不做任何清单维护，只把四个输入交给 `scripts/build-plan.py`（薄 CLI）。解析层拆成：

| 位置 | 职责 |
| --- | --- |
| `scripts/buildplan/api.py` | `Spec` / `Variant` / `Target` 类型，套件清单、官方架构、别名等公共工具 |
| `scripts/buildplan/engine.py` | 通用解析：四维过滤、护栏、架构解析、矩阵、下游清单 |
| `scripts/buildplan/specs/<distro>.py` | **一发行版一文件**，自动发现；新增发行版只加文件 |

因此引擎里不出现任何具体发行版名：套件来源、架构来源、别名策略、CI 额外依赖都是发行版
自己声明的。新增发行版用 `python3 scripts/new-distro.py --name <distro>` 生成骨架，用
`python3 scripts/build-plan.py --doctor` 自检，细节见 [extending.md](extending.md)。

- 套件清单从构建脚本自身读（`LIST_SUITES=1` / `--list-suites`），不会与脚本漂移。
- 架构取自 `scripts/suite-arches.py`（官方 `Release` 的 `Architectures:`），来源 URL 由各
  发行版 spec 的 `release_sources` 声明。deepin 的仓库路径与套件名不是一一对应
  （`/beige` 下同时有 `beige` 与 `crimson`），映射就写在 deepin spec 里。
  Alpine 只有 `--arch` 点名时才在计划阶段校验该架构；不点名时把“官方全集”交给发布脚本在
  下载前现查，避免计划阶段的 HEAD 抖动导致少构建一个架构。
- 未知取值直接报错并列出可选值，不做“猜一个”的降级。
- 护栏：解析出的任务数超过 `MAX_JOBS`（默认 20）且没有 `confirm` 时，在**请求官方架构之前**
  就失败，避免一次误触发跑 60 多个 job。
- `latest` / `lts` 只给本次真的构建到的套件生成别名（`dists/stable`、`dists/oldstable`、
  `meta-release`、`meta-release-lts`），不会每天做几次“目标不存在”的空操作；deepin 没有
  这两个别名（官方只有一条发布线）。
- 输出两份矩阵（rootfs / alpine）、一份人类可读计划，以及一份给下游仓库的
  `base-images.json`（`--manifest`，见 [derivatives.md](derivatives.md)）。清单是**全量目录**
  （全部发行版 × 套件 × 变体），不受本次 `--distro/--suite` 过滤影响，所以下游任何时候
  下载到的都是一份完整的底座清单；代价是生成时并行探测全部套件的官方架构，约一分钟。
  计划与清单同时写进 Actions 的 run summary，清单另作为 `base-images` artifact 保留 30 天。

## 任务

```
plan ─┬─ build-rootfs（矩阵：每套件一个 job，job 内架构串行，max-parallel 20）
      ├─ build-alpine（矩阵：只有 minirootfs 一种 kind）
      └─ promote（仅当 publish 且 rootfs 构建成功）
```

- `build-rootfs`：`debootstrap`/`mmdebstrap` 构建 + `publish-rootfs.sh push`；远古套件
  （buzz…slink）走 `debian-ancient.py`，deepin 走 `deepin-mmdebstrap.sh`。超时 360 分钟。
- `build-alpine`：`publish-alpine-image.sh` 下载官方 tarball 后合多架构索引。
  WSL 定制镜像（`wsl:alpine`）不在这里构建，见 `docs/derivatives.md` 的职责边界表。
- `promote`：只把已发布的套件索引 `skopeo copy --all` 成 `latest` / `lts`，digest 不变。

## 只重建部分架构时的索引合并

`arch` 选子集时，若按老逻辑直接推 `<suite>` 索引，标签上其余平台会一并消失。现在矩阵里带
`reuse` 标记（选了子集才为真），发布脚本据此：

1. `skopeo copy --all docker://<owner>/<distro>:<suite> oci:<layout>:<suite>` 把**已发布索引**
   连同各架构清单拉回本地布局；
2. `oci-rootfs-layout.py --merge` 只替换本次重建的平台，其余平台原样保留；
3. `skopeo copy --all` 把合并后的索引推回去。

因此 `distro=debian suite=bookworm arch=arm64` 只会重建 arm64，`debian:bookworm` 仍是 9 个
架构；注册表里不会出现临时逐架构标签（GHCR 不允许删除被索引引用的清单）。首次发布（注册表
里还没有该标签）会自动退化为普通发布。Alpine 走同一套逻辑（`--reuse-existing`）。

探测已有标签用 `skopeo inspect` 加 3 次退避重试：只有“确认不存在”才当作首次发布，网络/权限
错误直接终止发布，避免一次抖动被当成首次发布、把标签上其余平台覆盖掉。确实要整体覆盖时用
`reuse=never`。

## 发布机制

推送使用 OCI image layout + `skopeo copy --all`，不是 `docker import` + buildx：

- 层是原始压缩 tarball，保持 `docker import` 等价的内容与体积。
- 子清单按 digest 上传，注册表里只出现一个套件/版本标签。
- 索引的平台条目由 `oci-rootfs-layout.py` 根据架构生成（x86_64→amd64、x86→386、armel→arm/v5、
  armhf→arm/v7、ppc64el→ppc64le，Alpine 的 armhf 为 arm/v6）。
- 索引里**不会**出现 `unknown/unknown`：这条路径完全不走 buildx，所以没有 attestation 清单；
  即使被复用的已发布索引里残留了（老版本用 buildx 推的），`--reuse` 合并时也会按
  “没有 platform”过滤掉。GHCR 的 OS/Arch 页因此只显示真实架构。
- GHCR 推送与别名复制带 3 次指数退避；构建失败按 job 重跑（Actions「Re-run failed jobs」）。

## 依赖与缓存

- 构建依赖：`debootstrap`、`mmdebstrap`、`debian-archive-keyring`、`ubuntu-keyring`、
  `qemu-user-binfmt`、`skopeo`；`qemu-user-static` 在 Ubuntu 26.04 上已是虚拟包，不再直接安装。
- qemu：`docker/setup-qemu-action` 注册常见架构，`qemu-user-binfmt` 补 mipsel/ppc 等；
  warty/hoary 的 i386 额外用 Debian 的 `qemu-i386-static`（条件里同时要求本次确实构建 i386）。
- 缓存：`debootstrap` 的下载缓存按 `distro-suite-架构-hash(scripts)` 缓存；Alpine 没有编译
  环节（下载约 20 MB），不占 Actions 缓存配额。
- artifact：只上传 `*/logs/**` 与 `base-images.json`，不保留 rootfs tarball。

## 与旧流程的差异

- 原来的 `rootfs-images.yml` 与 `alpine-image.yml` 合并为 `images.yml`；后者原先会在
  `Dockerfile.alpine` / `alpine.ico` 变更时随 push 自动发布，现在只手动触发。
- 输入重命名：`distributions`→`distro`，`suites`→`suite`，`arches`→`arch`，新增 `variant`，
  新增 `confirm`。
- 默认不再是全量：默认必须给足维度；真正的全量需要显式 `confirm`。
- 部分架构重建不再丢平台（增量合并）。
- 新增 deepin 发行版（crimson / beige / apricot），固定 mmdebstrap，没有 latest/lts 别名。
- 新增 `base-images.json`：把“基础镜像清单”从“构建矩阵”里分出来，下游派生仓库可以只消费
  清单、不重跑解析（`--manifest` 可本地生成）。

## 实测记录

- 全量 `rootfs-images`（2026-11-18，旧工作流）：prepare + 62 个 build job + merge，
  单次运行 64/64 全部成功，墙钟 38 分 53 秒。
- 单套件 bookworm：9 架构索引，压缩层 31.63 MB，解包 94.5 MB，`apt update` / `apt install` 正常。
- deepin crimson（2026-11-28，本地）：`--variant=minbase` 产物 amd64 36.3 MB / arm64 约 50 MB
  （压缩），单层 gzip，`config.Cmd` 为 bash；rootfs 为 merged-usr（`/bin → usr/bin`），
  `/bin/sh → dash`，glibc 2.38-6deepin31、apt 2.8.4，chroot 内 `uname -m` 与 `apt` 均正常。
  amd64 原生构建约 80 秒；arm64 走 qemu-user 约 10 分钟（dpkg postinst 里的 perl 是瓶颈）。
- deepin 官方站点的 `HEAD` 返回 404，架构探测必须用 `GET`；crimson/beige 的 Release 声明
  `i386 amd64 arm64 riscv64 loong64`，apricot（20.x）只有 `amd64 i386`。
- 全量运行中镜像偶发 502（aliyun 的单个 deb）；脚本会清理并重试该架构，最多 2 次。
- 增量合并（本地布局验证）：两架构布局补建第三架构后为 3 条平台条目；重建同名架构时只替换
  该条目的 digest，条目数不变。
