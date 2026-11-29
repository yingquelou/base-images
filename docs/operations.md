# 维护者操作与权限

## GitHub 侧权限

- 工作流使用内置 `GITHUB_TOKEN`，**不需要额外 secrets**。
- 仓库设置 Settings → Actions → General → Workflow permissions 必须是
  **Read and write permissions**（`default_workflow_permissions: write`）。
- **已存在的包**需要在各包的 Package settings → Manage Actions access 里把
  `yingquelou/docker-images` 加为 **Write**；否则 `GITHUB_TOKEN` 会报
  `denied: permission_denied: write_package`。新建包由 Actions 首次推送时会自动获得写权限。
  需要授权的包：`debian`、`ubuntu`、`deepin`、`alpine`（`wsl` 已移交给 wsl-dockerd-rootfs，授权在该仓库做）。
- 包的可见性：现有四个包均为 public；新标签继承包可见性。新建包默认 private，需要手动改 public。
- 镜像带 `org.opencontainers.image.source` 标签，新版本会自动关联到本仓库。

## 手动运行

唯一入口是 `images.yml`，控制单位是四元组 `distro-suite-arch-variant`（省略后面的维度就
放大范围，全留空=全量，需 `confirm`）。

```bash
# 精准：Debian bookworm 只重建 arm64（其余 8 个架构由增量合并保留）
gh workflow run images.yml -f distro=debian -f suite=bookworm -f arch=arm64

# 一个套件的全部官方架构
gh workflow run images.yml -f distro=ubuntu -f suite=noble

# 冒烟：一个 Debian + 一个 Ubuntu 套件，各只构建 amd64
gh workflow run images.yml -f distro="debian ubuntu" -f suite="trixie noble" -f arch=amd64

# Alpine 最新稳定版（minirootfs 全架构）
gh workflow run images.yml -f distro=alpine

# Alpine 指定补丁版本的单个架构
gh workflow run images.yml -f distro=alpine -f suite=3.24.4 -f arch=x86_64

# 只构建不发布（验证脚本/看日志）
gh workflow run images.yml -f distro=debian -f suite=trixie -f publish=false

# 全量（两个发行版 + Alpine，必须显式确认）
gh workflow run images.yml -f confirm=true

# 换构建器（只影响 rootfs 变体，不改变四元组；deepin 固定 mmdebstrap）
gh workflow run images.yml -f distro=debian -f suite=bookworm -f builder=mmdebstrap

# deepin 单个四元组（arm64；deepin 的 latest/lts 不存在，只有套件标签）
gh workflow run images.yml -f distro=deepin -f suite=crimson -f arch=arm64

# 救急：不要合并已发布索引，直接用本次构建的架构覆盖标签（其余平台会消失）
gh workflow run images.yml -f distro=debian -f suite=bookworm -f arch=arm64 -f reuse=never
```

`plan` job 会在 run summary 里打印本次到底构建哪几个四元组、各自多少个架构，并附上
`base-images.json`（下游派生仓库用的基础镜像清单，同时作为 artifact 上传）；范围超过 20 个
任务时会直接失败并列出目标，此时要么缩小四元组，要么加 `confirm=true`。

失败后优先用 Actions 的「Re-run failed jobs」，只重跑失败套件；归档源限流通常重跑即可恢复。

## 发布后核对

```bash
# 每个套件应只有一个多架构标签，没有 <suite>-<arch>
gh api --paginate "/users/yingquelou/packages/container/debian/versions?per_page=100" \
  --jq '.[].metadata.container.tags[]' | sort

# 索引平台：单架构重建后仍应看到该套件的全部架构（增量合并生效）
docker buildx imagetools inspect ghcr.io/yingquelou/debian:bookworm
```

镜像内包管理自检：

```bash
docker run --rm --platform linux/amd64 ghcr.io/yingquelou/debian:bookworm \
  sh -c 'apt-get update && apt-get install -y --no-install-recommends hello && hello'
docker run --rm ghcr.io/yingquelou/alpine:3.24.4 sh -c 'apk update && apk add hello'
```

## 注册表回收

多架构镜像在 GHCR 里是「索引 + 若干子清单」，每个清单都是包的一个 version。索引有标签，
子清单没有；构建过几次就会攒下一堆无标签版本，包页面上一眼看去全是 digest。

`scripts/registry-gc.py` 按**可达性**清理，不看时间也不猜名字：

- 从真实标签（不匹配 `--internal-pattern`，默认 `staging-`）出发，沿索引递归展开，
  走得到的版本保留；
- 只带内部标签、或完全没标签的版本删掉；
- 比 `--min-age-hours`（默认 6 小时）更新的先不动，避免和飞行中的构建抢。

```bash
# 演练：只打印每个包会删多少
GH_TOKEN=... python3 scripts/registry-gc.py --package debian --package alpine

# 真删
GH_TOKEN=... python3 scripts/registry-gc.py --package debian --apply
```

`gc.yml` 每周一跑一次，只盘点不删：有孤儿会在 Actions 上打一条 warning，把「该清了」
变成可见的提示。包清单来自 `build-plan.py --list-packages`，新增发行版自动纳入回收范围。

为什么自动盘点、手动删除：工作流令牌（`GITHUB_TOKEN`）能读版本列表，但删用户级包的
版本会 404——这一段只认 `delete:packages`。所以真删二选一：

- 本地跑一次 `GH_TOKEN=... python3 scripts/registry-gc.py --package <pkg> --apply`（当前 PAT 就够）；
- 或者给仓库配上 `GHCR_TOKEN`（PAT，含 `delete:packages`），再在 Actions 里勾 `apply`。

## 常见问题

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `计划范围超过护栏` | 四元组给得太粗，解析出超过 20 个任务 | 补 `distro/suite/arch` 收敛范围；确需大范围时加 `confirm=true` |
| `套件过滤没有匹配到任何目标` | 套件名拼错，或该套件属于另一个发行版 | 报错里列了全部可选值，注意 `debian:bookworm` 这种带前缀写法 |
| 单架构重建后索引里只剩一个平台 | 注册表里原本没有该标签（首次发布），或发布时没带 `reuse` | 矩阵里 `reuse` 由 plan 依据“选的架构≠官方架构”自动置位，确认没有手改脚本 |
| `无法确认 <distro>:<suite> 是否已发布` | 探测已有索引时网络/权限出错（非 404） | 检查 GHCR 凭据与包级 Write 权限后重跑；确实要覆盖时用 `reuse=never` |
| `E: Package 'qemu-user-static' has no installation candidate` | Ubuntu 26.04 把它变成虚拟包 | 用 `qemu-user-binfmt` / `qemu-user`，不要直接装 `qemu-user-static` |
| `unknown flag: --authfile` | `--authfile` 是 skopeo 全局参数 | 写成 `skopeo --authfile … copy …` |
| `denied: permission_denied: write_package` | 包级 Actions access 没有 Write，或仓库默认权限是只读 | 见上面「GitHub 侧权限」，两层都要配 |
| warty/hoary i386 `Inconsistency detected by ld.so … _dl_sysinfo_dso` | 2004–2005 年的 glibc 与新内核不兼容 | 已用 Debian `qemu-i386-static` 注册 binfmt，慢但可用 |
| 归档套件失败 | `archive.debian.org` / 旧 Ubuntu 归档限流或 Release 过期 | 重跑对应套件 job |
| `latest`/`lts` 没动 | 目标官方版本本次没有构建 | 别名只给本次构建到的套件；构建对应套件后才会前进 |
| deepin 构建报 404（`dists/<suite>/Release`） | 仓库路径与套件名不是一一对应：`crimson`/`beige` 在 `/beige` 下，`apricot` 在 `/deepin` 下 | 用脚本内置映射；要换镜像站时设 `DEEPIN_MIRROR_CRIMSON=…` |
| deepin 架构探测返回 404 | 该站点不支持 `HEAD` | 用 `GET`（`suite-arches.py` 与构建脚本都已这样实现） |
| deepin 构建时 `NO_PUBKEY` / 签名校验失败 | 默认就用 `[trusted=yes]`（deepin 没有稳定的 keyring 分发路径） | 若要校验，从 pool 取 `deepin-keyring` 解出 gpg，用 `DEEPIN_KEYRING=/path/x.gpg` |
| deepin arm64/riscv64/loong64 构建很慢 | 全程 qemu-user 模拟（dpkg postinst 里的 perl 尤其慢） | 正常现象；单套件单架构通常 10–30 分钟 |

## 冻结标签

以下标签保留但不再更新，供既有引用继续拉取；`latest` / `lts` 不再指向它们：

- `debian:forky`：此前 `debian:latest` 指向的 testing 内容；脚本只构建 stable/oldstable 与归档套件。
- `ubuntu:stonking`：此前 `ubuntu:latest` 指向的 26.10；官方 `meta-release` 未列入该版本。
- `alpine:3.24.2`：**已重建**为官方全量 9 架构的多架构索引（此前那批只含
  `linux/x86`、`linux/x86_64` 两个平台）。它原来挂着的 `alpine:3.24.2-x86_64`、
  `alpine:3.24.2-x86` 是打在索引子清单上的逐架构标签，重发后旧子清单变孤儿，
  这两个标签已随之删除——删除它们不会破坏任何索引。
- `ubuntu:<suite>-amd64` / `-i386`（88 个）与 `debian:lenny-i386`：旧的逐架构标签，已停止更新，
  内容会停留在旧构建，不要用于新部署。

不删除这些标签：GHCR 只能按版本删除且不可恢复，误删会直接断掉现有引用。唯一的例外是
**索引子清单上的逐架构标签**——索引重建后它们指向的子清单已不在任何索引里，删标签只是
回收孤儿，不会让别的引用失效（`registry-gc.py` 的演练会先把这类版本标成「待删」）。
