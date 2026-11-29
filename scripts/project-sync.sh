#!/usr/bin/env bash
# 把 base-images 体系里的仓库收进同一个 GitHub Project（幂等，可重复执行）。
#
# 体系边界（谁生产什么）：
#   base-images         L3 纯 OCI 分发基础镜像（debian / ubuntu / deepin / alpine）
#   toolchain-images    L2 派生镜像（gcc / clang / node，按包管理器族分 Dockerfile）
#   wsl-images          L1 WSL 基础镜像（wsl:<distro>）+ L0 带 dockerd 的 rootfs
#
# 需要令牌带 project + repo 权限（`gh auth refresh -s project`）。
#
# 用法：
#   scripts/project-sync.sh                 # 用默认标题
#   scripts/project-sync.sh --title "..."   # 另起一个项目
#   scripts/project-sync.sh --dry-run       # 只打印将执行的动作
set -euo pipefail

OWNER=${IMAGE_OWNER:-yingquelou}
TITLE="Linux 镜像体系"
# 仓库改名前的标题：找到就就地改名，避免又建一个空项目
LEGACY_TITLE="docker-images 镜像体系"
REPOS=("$OWNER/base-images" "$OWNER/toolchain-images" "$OWNER/wsl-images")
DRY=0

while [ $# -gt 0 ]; do
    case "$1" in
        --title)   TITLE=$2; shift 2 ;;
        --owner)   OWNER=$2; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *)         echo "未知参数：$1" >&2; exit 2 ;;
    esac
done

log()  { printf '[project] %s\n' "$*"; }
run()  { if [ "$DRY" = "1" ]; then printf '  DRY: %s\n' "$*"; else "$@"; fi; }

# 1) 找到或创建 project（老标题存在时就地改名，不要新建空项目）
number=$(gh project list --owner "$OWNER" --format json --limit 100 \
    --jq ".projects[] | select(.title == \"$TITLE\") | .number" | head -1)

if [ -z "$number" ] && [ -n "$LEGACY_TITLE" ]; then
    legacy=$(gh project list --owner "$OWNER" --format json --limit 100 \
        --jq ".projects[] | select(.title == \"$LEGACY_TITLE\") | .number" | head -1)
    if [ -n "$legacy" ]; then
        if [ "$DRY" = "1" ]; then
            printf '  DRY: gh project edit %s --owner %s --title %s\n' "$legacy" "$OWNER" "$TITLE"
        else
            gh project edit "$legacy" --owner "$OWNER" --title "$TITLE" >/dev/null
            log "项目改名：#$legacy「$LEGACY_TITLE」→「$TITLE」"
        fi
        number=$legacy
    fi
fi

if [ -z "$number" ]; then
    log "创建 project：$TITLE"
    if [ "$DRY" = "1" ]; then
        printf '  DRY: gh project create --owner %s --title %s\n' "$OWNER" "$TITLE"
        number="<新建>"
    else
        number=$(gh project create --owner "$OWNER" --title "$TITLE" --format json --jq '.number')
        log "已创建 #$number"
    fi
else
    log "复用已有 project：#$number"
fi

# 2) 关联仓库（一个 project 可以挂多个仓库，这是“同一体系”的可见表示）
for repo in "${REPOS[@]}"; do
    if [ "$DRY" = "0" ]; then
        if gh project link "$number" --owner "$OWNER" --repo "$repo" 2>/dev/null; then
            log "关联仓库 $repo"
        else
            log "仓库 $repo 已关联（或无需再关联）"
        fi
    else
        printf '  DRY: gh project link %s --owner %s --repo %s\n' "$number" "$OWNER" "$repo"
    fi
done

# 3) 每层留一条说明条目，项目打开就能看清分工（已存在则跳过；改名则就地更新）
item_id() {
    gh project item-list "$number" --owner "$OWNER" --format json --limit 100 \
        --jq ".items[] | select(.content.title == \"$1\") | .content.id" | head -1
}

item_add() {
    local title=$1 body=$2 legacy=${3:-}
    if [ "$DRY" = "1" ]; then
        printf '  DRY: gh project item-create <%s>\n' "$title"
        return
    fi
    if [ -n "$(item_id "$title")" ]; then
        log "条目已存在：$title"
        return
    fi
    if [ -n "$legacy" ]; then
        local old
        old=$(item_id "$legacy")
        if [ -n "$old" ]; then
            gh api graphql -f query='mutation($id:ID!,$title:String!,$body:String!) {
                updateProjectV2DraftIssue(input:{draftIssueId:$id,title:$title,body:$body}) {
                    draftIssue { id title } } }' \
                -f id="$old" -f title="$title" -f body="$body" >/dev/null
            log "条目改名：$legacy → $title"
            return
        fi
    fi
    gh project item-create "$number" --owner "$OWNER" --title "$title" --body "$body" >/dev/null
    log "新增条目：$title"
}

item_add "L3 纯 OCI 分发基础镜像（base-images）" \
"仓库：$OWNER/base-images
产物：debian / ubuntu / deepin 的 rootfs、alpine 的 minirootfs（ghcr.io/$OWNER/<distro>:<suite>）
入口：images.yml（手动）、build-plan.py（四元组 distro-suite-arch-variant）
下游契约：base-images.json（--manifest），被 toolchain-images 与 wsl-images 消费
回收：gc.yml + scripts/registry-gc.py（判定逻辑的唯一实现）" \
"L3 纯 OCI 分发基础镜像（docker-images）"

item_add "L2 派生镜像（toolchain-images）" \
"仓库：$OWNER/toolchain-images
产物：gcc / clang（apk + deb 两族）、node（apk）——ghcr.io/$OWNER/<variant>:<suite>
入口：derived.yml（手动）、derived-plan.py（消费上游 base-images.json）
发布：增量重建按 digest 推送后合并索引，中间结果不占标签
回收：gc.yml（复用上游 registry-gc.py）" \
"L2 派生镜像（compiler-images）"

item_add "L1 WSL 基础镜像 + L0 dockerd rootfs（wsl-images）" \
"仓库：$OWNER/wsl-images
产物：ghcr.io/$OWNER/wsl:<distro>（带 wsl.conf 与发行版图标）、ghcr.io/$OWNER/wsl-dockerd-rootfs:<distro>
入口：wsl-base.yml（手动）、scripts/wsl-plan.py（底座与平台来自上游清单）
回收：gc.yml（复用上游 registry-gc.py）" \
"L1 WSL 基础镜像 + L0 dockerd rootfs（wsl-dockerd-rootfs）"

log "完成：https://github.com/users/$OWNER/projects/$number"
