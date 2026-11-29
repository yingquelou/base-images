# 扩展四元组

四元组 `<distro>-<suite/version>-<arch>-<variant>` 的四个维度都允许新增取值。接入方式按
“要改多少东西”分三档，**只有第一档是常态**：大多数扩展只动一个文件。

| 要加的东西 | 需要改的地方 | 影响面 |
| --- | --- | --- |
| 新发行版 | `scripts/buildplan/specs/<name>.py` 一个文件（+ 构建脚本） | 引擎、工作流、发布脚本都不用改 |
| 已有发行版加变体 | 该发行版 spec 的 `VARIANTS` | 同上 |
| 新构建/发布管线 | spec 的 `pipeline` + `.github/workflows/images.yml` 加一个 job | 需要写发布步骤 |

发行版列表不是常量：`scripts/buildplan/specs/` 是自动发现的，丢一个模块进目录就等于登记。
忘记登记不会“静默跳过”，`--distro` 会直接报 `未知发行版` 并列出可选值。

## 一、新增发行版

### 0. 生成骨架

```bash
python3 scripts/new-distro.py --name rocky --builder mmdebstrap \
    --release-url https://dl.rockylinux.org/pub/rocky/{suite}/Release --order 35
```

会生成 `scripts/buildplan/specs/rocky.py` 与 `scripts/rocky-mmdebstrap.sh`：spec 已经能
被自动发现，构建脚本已经实现了 `LIST_SUITES` / `ONLY` / `ARCHES` / 产物命名 / 产物校验，
只剩 `build_rootfs()` 里的引导命令和套件清单要填。同名文件默认拒绝覆盖。

### 1. 写 spec

也可以手工复制最接近的现有 spec。以 Debian 系（debootstrap/mmdebstrap 生成 rootfs）为例：

```python
# scripts/buildplan/specs/rocky.py
from .. import api
from ..api import Spec, Variant, make_target

_NAME = "rocky"
_ROOTFS = Variant(
    name="rootfs",                       # 四元组的 variant 取值
    kind="rootfs",                       # 管线内的形态（工作流用它区分步骤）
    script="scripts/%s-%s.sh" % (_NAME, "{builder}"),  # 支持 {builder}
    default=True,                        # 省略 variant 时的默认值
    shell="bash",                        # 导入后的 CMD 解释器
)

VARIANTS = (_ROOTFS,)

def enumerate_targets(builder, suite_tokens):
    script = _ROOTFS.script.format(builder=builder)
    modern = set(api.shell_suites(script, modern=True))
    return [make_target(_NAME, _ROOTFS, suite, builder, suite in modern)
            for suite in api.shell_suites(script)]

def arches_for(suite, modern):
    return api.release_arches(_NAME, suite, modern)

RELEASE_URLS = ["https://example.org/dists/{suite}/Release"]

def release_sources(suite):
    return [url.format(suite=suite) for url in RELEASE_URLS]

SPEC = Spec(
    name=_NAME,
    order=35,                 # 计划表与矩阵的排序
    variants=VARIANTS,
    enumerate=enumerate_targets,
    arches_for=arches_for,
    release_sources=release_sources,   # suite-arches.py 用它读 Architectures
)
```

关键约定：

- **套件清单从构建脚本读**（`LIST_SUITES=1`），不要在这里再抄一份，否则一定会漂移。
- **架构从官方 `Release` 读**（`release_sources`）或自有发布源读（`arches_for`）。两者都失败
  时返回 `None`，引擎会区分“被点名的套件直接报错 / 非点名的套件跳过并警告”。
- **产物文件名必须是 `<distro>-<suite>-<arch>-rootfs.tar[.gz]`**，并在 `<distro>/` 目录下。
  `publish-rootfs.sh` 按这个约定解析，发行版名不再有枚举。
- 发行版名用小写字母/数字（不能带 `-`），会直接成为镜像名的一部分：
  `ghcr.io/yingquelou/<distro>:<suite>`。

### 2. 写构建脚本

沿用 `scripts/debian-mmdebstrap.sh` 的结构：`ONLY` 选套件、`ARCHES` 选架构、
`LIST_SUITES=1` 只打印清单、产物写到 `<distro>/<distro>-<suite>-<arch>-rootfs.tar.gz`、
日志写 `<distro>/logs/`。工作流只调用它，不关心内部实现。

如果该发行版需要额外的密钥环，把它写进 spec 的 `ci_packages`（例如 `("rocky-release",)`），
工作流会按矩阵安装；只有需要**非 apt** 依赖时，才要改 `.github/workflows/images.yml` 的
`Install build dependencies`。

### 3. 验证

```bash
python3 scripts/build-plan.py --list-distros    # 是否被发现
python3 scripts/build-plan.py --doctor          # 脚本存在 / 套件清单可读 / 官方架构可解析
python3 scripts/build-plan.py --distro rocky --suite <suite> --arch amd64
python3 scripts/suite-arches.py --distro rocky --suite <suite> --modern
python3 scripts/build-plan.py --distro rocky --manifest - | head -30

# 产物发布预演（不真推）
DRY_RUN=1 scripts/publish-rootfs.sh push --dir rocky
```

`--doctor` 是加发行版时最省事的一步：它会对每个 spec 检查构建入口是否存在、套件清单能否
读出、首个现代套件的官方架构能否解析，任何一项失败都以非零码退出。

再跑一次单四元组的 Actions（`gh workflow run images.yml -f distro=rocky -f suite=<suite> -f arch=amd64`），
确认矩阵里 `distro/suite`、日志 artifact、`<distro>:<suite>` 标签都对。

### 4. 文档

README 的镜像表、[derivatives.md](derivatives.md) 的“已发布的基础镜像”、
[ci.md](ci.md) 的输入说明各加一行。文档里不再需要维护“发行版枚举”——它们都在
`--list-distros` 的输出里。

**仓库 topics 不用手改列表。** 发行版名从 `scripts/buildplan/specs/*.py` 自动派生，
新增 spec 落地后跑一次同步即可：

```bash
python3 scripts/repo-topics.py          # 只报告差异（有差异时退出码 3）
python3 scripts/repo-topics.py --apply  # 写回远端
```

`.github/topics.json` 里只声明固定项（角色类 `docker` / `oci` / `multi-arch` 等），
派生项不必写。别再用 `gh api -X PUT .../topics` 手工改：那个接口是**整体覆盖**语义，
漏抄一项就静默丢 topic。

三个仓库的定期对账在 `.github/workflows/topics.yml`，分工跟 `gc.yml` 一样是
**盘点自动、写回手动**：每周一比对一次，有差异只打 warning。要真写有两条路——本地跑
`scripts/repo-topics.py --apply`（用你自己的 gh 凭据），或者给仓库配
`secrets.TOPICS_TOKEN`（PAT，需 `repo` 权限）后在 Actions 里勾 `apply`。
内置令牌写不了 topics，没有 PAT 时勾 apply 会直接失败并说明原因。

## 二、已有发行版新增变体

改该发行版 spec 的 `VARIANTS`，声明新变体属于哪个 `pipeline`。例如给 Debian 加一个
`minimal` 变体（复用现有的 `rootfs` 管线，只是换一个剪裁脚本）：

```python
_MINIMAL = Variant(
    name="minimal",
    kind="rootfs",
    pipeline="rootfs",                 # 走 build-rootfs 管线
    script="scripts/debian-minimal.sh",  # 入口必须存在，--doctor 会检查
    shell="sh",
    fixed_arches=("amd64", "arm64"),
)
VARIANTS = (_MAIN, _ANCIENT, _MINIMAL)
```

- `pipeline` 决定进哪条矩阵（当前只有 `rootfs` → `build-rootfs`，`alpine` → `build-alpine`）。
  没有对应 job 的 pipeline 会被引擎直接拒绝，而不是悄悄不构建；新增 pipeline 必须同时给
  工作流加 job。
- `fixed_arches` 非空表示不查官方 Release（已知架构的变体）。
- `defer_arches=True` 表示未点名架构时把枚举交给发布脚本（下载型变体，避免计划阶段抖动）。
- 发布名默认 `{distro}:{suite}`；需要独立镜像名时用 `image="名字:标签"`（如 `foo:bar`）。
  独立镜像名意味着一个新的 GHCR 包，要么首次由本仓库创建，要么先给本仓库 Actions 写权限。

WSL 这类带平台专有定制的镜像不要加进来：它不是纯 Linux 分发基础镜像，属于 WSL 场景，
在 [wsl-images](https://github.com/yingquelou/wsl-images) 维护。

Variant 全部字段：

| 字段 | 作用 |
| --- | --- |
| `name` | 四元组的 `variant` 取值 |
| `kind` | 管线内的形态，工作流用 `matrix.kind` 区分子步骤 |
| `pipeline` | `rootfs` 或 `alpine`，决定矩阵归属 |
| `script` | 构建入口，支持 `{builder}`；下载型变体可留空 |
| `builder` | 固定构建器；`None` 表示跟随 `--builder` |
| `default` | 省略 variant 时是否默认选中 |
| `image` | 发布镜像名模板 |
| `shell` | 导入后的 CMD 解释器 |
| `fixed_arches` | 固定架构集合，非空则跳过官方解析 |
| `defer_arches` | 架构枚举推迟到发布脚本 |
| `platforms` | buildx 用的 docker 平台串 |

发行版级字段（`Spec`）：

| 字段 | 作用 |
| --- | --- |
| `name` | 四元组的 `distro` 取值，也是镜像名 |
| `order` | 计划表与矩阵排序 |
| `variants` | 变体列表 |
| `enumerate` | `(builder, suite_tokens) -> [Target]`，套件清单的来源 |
| `arches_for` | `(suite, modern) -> [arch]` 或 `None`（解析失败） |
| `release_sources` | `suite -> [Release URL]`，`suite-arches.py` 用 |
| `builders` | `--builder` 的可选实现；新构建器在这里登记，CLI 自动收录 |
| `ci_packages` | CI runner 上额外要装的系统包（例如自有 keyring），随矩阵下发 |
| `promote` | `built -> (latest, lts)`，只有 debian/ubuntu 需要 |
| `note` | 计划表头提示（例如 builder 被固定） |

## 三、新增管线

`pipeline` 是“怎么构建 / 怎么发布”的抽象。加一条新管线要动工作流：

1. spec 里声明 `pipeline="<name>"`；
2. `.github/workflows/images.yml` 加一个 job，用 `needs.plan.outputs.<name>_matrix`；
3. 引擎的矩阵输出需要增加一组 `<name>_matrix` / `<name>_count`（`engine.run` 里的
   `emit_github_output`）；
4. 引擎对未知 pipeline 会报错，所以漏改不会被静默忽略。

除非确实有新的构建机制，优先复用 `rootfs` / `alpine` 两条现成管线。

## 四、派生变体不在本仓库

`gcc`、`python` 这类“在基础镜像上再装东西”的镜像由下游仓库构建，见
[derivatives.md](derivatives.md)。传 `--variant gcc` 会得到明确提示而不是“未知变体”。
