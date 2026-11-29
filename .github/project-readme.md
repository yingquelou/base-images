## 这是什么

Linux 镜像体系的总览页。三层产物全部发布在 `ghcr.io/yingquelou`，包均为 public，可直接 `docker pull`。

| 层 | 仓库 | 产物 | 触发 |
| --- | --- | --- | --- |
| L3 基础镜像 | [base-images](https://github.com/yingquelou/base-images) | `ghcr.io/yingquelou/<distro>:<suite>` — debian / ubuntu / deepin 的 rootfs，alpine 的 minirootfs | `images.yml` |
| L2 派生镜像 | [toolchain-images](https://github.com/yingquelou/toolchain-images) | `ghcr.io/yingquelou/<tool>:<suite>` — gcc / clang / node | `derived.yml` |
| L1 WSL 底座 | [wsl-images](https://github.com/yingquelou/wsl-images) | `ghcr.io/yingquelou/wsl:<distro>` — 带 `wsl.conf` 与发行版图标 | `wsl-base.yml` |
| L0 WSL 成品 | 同上 | `ghcr.io/yingquelou/wsl-dockerd-rootfs:<distro>` — 内置 dockerd | 同上 |

## 不变量

- **清单是唯一契约**：`base-images` 的 `base-images.json`（`build-plan.py --manifest`）是全量目录，下游只读它，不各自维护发行版列表。
- **发布不落中间标签**：增量重建用 `push-by-digest` 推子清单，再 `imagetools create` 合并索引，未重建平台保留原 digest；最终标签只指向完整索引。
- **回收只看可达性**：从真实标签沿索引递归展开，走不到的版本才删。判定逻辑只有一份实现（`base-images/scripts/registry-gc.py`），三个仓库共用。
- **元数据声明在 Git 里**：`topics` 由各仓 `.github/topics.json` 声明，派生项（发行版名、工具名）从 `specs/*.py`、`Dockerfile.*` 自动生成，不手工维护列表。
- **范围只会被输入收窄**：四元组从后往前留空逐级放大，点名的部分不会被隐式扩大。

## 已知限制

- **删除类操作必须人工带令牌**：删包版本（`gc --apply`）要 `delete:packages`，写 topics 要 Administration，写本 Project 要 `project`。工作流内置的 `GITHUB_TOKEN` 一律拿不到，这是策略不是缺陷。
- **deepin beige 的 i386 不可构建**：官方仓库 `main/binary-i386` 缺 `dpkg`（essential），计划阶段已排除。
- **topics 里的发行版名要跟**：它是搜索关键词而非承诺，新增发行版时回补一条。
- **架构以官方 Release 为准**：现代套件的 `i386` 在 amd64 runner 上原生执行，不需要 qemu；只有 warty / hoary 那类 2004 年的 glibc 才需要临时装 `qemu-i386-static`。

## 路线

下方条目即开发路线，按 `Status` 分组：`Done` 是已落地的能力，`Todo` 是待办。条目正文写「做了什么 / 为什么这么做 / 怎么验收」，便于日后回看决策而不是只看结论。

路线由 `base-images/.github/roadmap.json` 声明，`scripts/project-sync.sh` 按标题幂等对账——不要在网页上直接改条目，改声明再跑一次。
