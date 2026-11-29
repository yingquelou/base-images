# 派生镜像的契约

本仓库只构建**基础镜像**（Linux 分发本身：Debian / Ubuntu / deepin 的 rootfs、Alpine 的
minirootfs）。gcc、python 这类“在基础镜像之上再装东西”的镜像属于**派生镜像**，由
[下游仓库](#下游仓库怎么接)构建。

WSL 定制镜像（`wsl:<distro>`，带 `wsl.conf` 与发行版图标）也不在本仓库：它不是「纯 Linux
分发」，而是 WSL 场景的产物，由 [wsl-images](https://github.com/yingquelou/wsl-images)
维护（它同时消费这份清单里的 `alpine` 作为底座）。

## 三层分工

同一套四元组契约下有三个仓库，分工固定：

| 层 | 仓库 | 产物 |
| --- | --- | --- |
| L3 纯 OCI 分发基础镜像 | base-images（本仓库） | `<distro>:<suite>`（debian / ubuntu / deepin / alpine） |
| L2 派生镜像 | [toolchain-images](https://github.com/yingquelou/toolchain-images) | `<variant>:<suite>`（gcc / clang / node） |
| L1 WSL 基础镜像 + L0 dockerd rootfs | [wsl-images](https://github.com/yingquelou/wsl-images) | `wsl:<distro>`、`wsl-dockerd-rootfs:<distro>` |

下游只读本仓库的 `base-images.json` 拿底座，不各自维护发行版清单；注册表回收逻辑也只有
`scripts/registry-gc.py` 一份，另外两个仓库的 `gc.yml` 直接取它。三者的同名工作流派生关系
写在一个 GitHub Project 里（「Linux 镜像体系」）。

Project 只是渲染结果，内容全在 Git 里：

| 文件 | 内容 |
| --- | --- |
| `.github/project-readme.md` | 项目顶部说明：分层表、不变量、已知限制 |
| `.github/roadmap.json` | 路线条目：标题 / 状态（`Done`·`Todo`）/ 正文（做了什么、为什么、怎么验收） |

`scripts/project-sync.sh` 按标题幂等对账：`--dry-run` 只报差异，`--prune` 才删声明里已不存在的
条目。**不要在网页上直接改条目**——下次对账会被声明覆盖。这个脚本只在本地跑：Project 即使
只读也要 `read:project`，Actions 内置的 `GITHUB_TOKEN` 拿不到（`gh auth refresh -s project`）。

这条边界不只是仓库划分，也决定了四元组里 `variant` 这一维的含义：在本仓库它是基础镜像的
形态（`rootfs` / `minirootfs`），在下游仓库它是派生变体的名字（`gcc` / `python` …）。
两边共用同一套解析语义，基础镜像这边用一份机器可读清单交付。

## 为什么要在本仓库留这个维度

派生镜像的构建范围同样是四元组：

```
<distro>-<suite>-<arch>-<variant>
debian-bookworm-arm64-gcc        下游：gcc 允许每个 base 的架构不一致
debian-bookworm-arm64-rootfs     本仓库：基础 rootfs
```

如果基础镜像这边没有 `variant` 维度，下游就只能用 `distro-suite-arch` 三元组，一旦某个
派生变体只覆盖部分架构（很常见：python 某些版本没有 i386 轮子），三元组就表达不了
“只重建 arm64 的 python”，只能整体重跑或靠脚本约定，双方很快漂移。

因此本仓库把 `variant` 保留为四元组的最后一维，并在 `scripts/build-plan.py` 里明确：

- 基础变体是可构建的（`rootfs` / `minirootfs`）；
- 派生变体不是本仓库的构建目标，传进来会直接报错并指路到本文档，而不是当成“未知变体”。

## 下游仓库怎么接

### 1. 取基础镜像清单

两种方式，内容一致：

```bash
# 本地：只解析，不构建
python3 scripts/build-plan.py --manifest base-images.json

# Actions：plan job 已经产出 artifact（名字 base-images，保留 30 天）
gh run download <run-id> -n base-images
```

清单结构（`schema: 1`）：

```json
{
  "schema": 1,
  "generated": "2026-11-28T13:35:24Z",
  "registry": "ghcr.io/yingquelou",
  "base_variants": { "debian": ["rootfs"], "deepin": ["rootfs"], "alpine": ["minirootfs"] },
  "targets": [
    {
      "distro": "deepin",
      "family": "deb",
      "suite": "crimson",
      "variant": "rootfs",
      "kind": "rootfs",
      "image": "ghcr.io/yingquelou/deepin:crimson",
      "tags": ["crimson"],
      "arches": ["i386", "amd64", "arm64", "riscv64", "loong64"],
      "platforms": {
        "i386": "linux/386",
        "amd64": "linux/amd64",
        "arm64": "linux/arm64",
        "riscv64": "linux/riscv64",
        "loong64": "linux/loong64"
      }
    }
  ],
  "aliases": { "latest": ["debian:trixie"], "lts": ["debian:bookworm"] }
}
```

`arches` 是官方声明、且本仓库会发布的架构集合。下游据此生成自己的矩阵，不要在脚本里
再抄一份发行版清单——那是漂移的起点。

清单是**全量目录**：它列出本仓库注册的全部发行版 × 套件 × 变体，不随生成时那次运行的
`--distro/--suite` 过滤条件收窄。下游不该因为“上游最近一次只构建了 alpine”而拿不到
`debian`——这正是把清单从构建矩阵里分出来的原因。代价是生成时要探测约 66 个套件的官方
架构（并行，CI 里约一分钟）。

`platforms` 是这些架构名对应的 OCI 平台串（同一个架构在不同发行版里叫法不同：
`amd64`/`x86_64`、`arm64`/`aarch64`，`armhf` 在 Alpine 是 ARMv6 而在 Debian 是 ARMv7）。
它和发布时写进索引的平台串同源（`scripts/buildplan/platforms.py`），下游可以直接拼
`docker buildx build --platform`，不用自己维护翻译表。

`family` 是包管理器族（`deb` / `apk`）。下游按族决定安装命令，不必按发行版名写死分支
——新接入的 deb 系发行版会自动落进已有的派生变体，不需要改下游。

### 2. 生成派生矩阵

下游只加一维（派生变体），其余三维照抄：

```
targets × derived_variants → <distro>/<suite>@<arch> 的构建任务
image_ref = ghcr.io/yingquelou/<derived>:<suite>      例：gcc:bookworm
```

注意事项：

- **架构必须落在 `arches` 里**。基础镜像发布的是多架构索引，`docker pull` 会按设备选平台；
  下游若构建了基础镜像没有的架构（比如给 `deepin:crimson` 造 `armhf`），拉取会直接失败。
- **`image` 是索引引用，不是 digest**。需要可复现构建时，下游自己做
  `skopeo inspect --raw` 取 digest 并固定；本仓库不承诺 digest 稳定（基础镜像会重建）。
- **别名（`latest` / `lts`）只在本次构建到的套件上移动**。下游跟随别名会拿到“最近一次
  基础镜像更新”，跟随 `<suite>` 则更稳，按场景选。
- **单架构重建同样要合并**：下游只重建 `gcc:bookworm` 的 arm64 时，发布前必须把已发布的
  索引拉回来再 `--merge`，否则标签会丢掉其余平台。本仓库的 `oci-rootfs-layout.py --merge`
  可以直接复用（见 [docs/build.md](build.md#发布)）。

### 3. 下游的变体命名

推荐一仓一变体（`gcc` 仓库只发布 `ghcr.io/yingquelou/gcc:<suite>`），这样四元组的
`variant` 与镜像名一一对应，矩阵可读性与本仓库一致。若要一仓多变体，标签用
`<suite>-<variant>`，但不要引入 `-<arch>` 后缀——架构只作为索引里的 platform 存在。

参考实现：[`toolchain-images`](../toolchain-images)（gcc / clang / node）。它按本文的契约
消费清单——`family` 决定装包命令、`platforms` 决定 buildx 平台、`tags` 里的 `latest`
决定别名标签——没有任何发行版清单或架构翻译表；加一个变体只加一个 spec 文件。

### 4. 从现状迁移

已经存在的下游仓库通常停在更早的形态，典型是「只跟 Alpine、标签写死 `alpine`」：

```dockerfile
FROM ghcr.io/yingquelou/alpine:latest      # 浮动别名，拿不到版本与架构信息
# 发布成 ghcr.io/yingquelou/gcc:alpine
```

对照清单升级时只需要三步：

1. `FROM` 换成清单里某个 target 的 `image`（或显式用 `tags` 里的 `latest` 保持浮动语义）；
2. 标签从 `<variant>` 改成 `<suite>`（`gcc:3.24.4`），需要兼容旧引用时把 `gcc:alpine`
   用 `skopeo copy --all` 指过去，和本仓库的 `latest` / `lts` 是同一套做法；
3. 矩阵从「一个变体」变成「targets × 派生变体 × 该 target 的 arches」，架构维度直接
   取清单里的 `arches`，不要自己再抄一份。

迁移前后的语义差别要说清楚：`alpine:latest` 是浮动的，基础镜像重建后派生镜像并不自动
跟随；改成 `<suite>` 后至少能明确“这一版是给哪个底座做的”，需要严格对应时再固定 digest。

## 边界速查

| 事项 | 本仓库 | 下游仓库 |
| --- | --- | --- |
| Debian/Ubuntu/deepin rootfs、Alpine minirootfs | 构建、发布 | 消费 |
| `wsl:alpine` 等 WSL 定制镜像 | —（已移交） | 由 wsl-images 构建 |
| gcc / python / node / rust 等工具链镜像 | — | 构建、发布 |
| 套件清单、官方架构解析 | 维护（唯一来源） | 读清单 |
| 基础镜像的 `latest` / `lts` 别名 | 维护 | 消费 |
| 派生镜像的版本与兼容矩阵 | — | 维护 |

## 已发布的基础镜像

| 包 | 内容 | 平台 |
| --- | --- | --- |
| `ghcr.io/yingquelou/debian` | Debian 各套件 rootfs | 套件官方架构 |
| `ghcr.io/yingquelou/ubuntu` | Ubuntu 各套件 rootfs | 套件官方架构 |
| `ghcr.io/yingquelou/deepin` | deepin 各套件 rootfs（crimson / beige / apricot） | 套件官方架构 |
| `ghcr.io/yingquelou/alpine` | Alpine minirootfs | 官方全部架构 |

deepin 是这条边界的直接受益者：Docker Hub 的 `linuxdeepin/deepin` 只有一个 amd64
manifest，而官方仓库本身提供 `i386 amd64 arm64 riscv64 loong64`——本仓库按官方架构发布
多架构索引，arm64 设备（Android 上的容器运行时、ARM 服务器）才有可用的基础镜像。
