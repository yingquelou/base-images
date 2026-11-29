#!/usr/bin/env bash
# 把 Linux 镜像体系的三个仓库收进同一个 GitHub Project，并把「体系说明 + 开发路线」渲染上去。
#
# 两份声明是唯一来源，Project 只是渲染结果：
#   .github/project-readme.md   Project 顶部说明（分层、不变量、已知限制）
#   .github/roadmap.json        路线条目（title / status / body），按标题幂等对账
#
# 需要令牌带 project + repo 权限（`gh auth refresh -s project`）。Project 即使只读也要
# read:project，Actions 内置的 GITHUB_TOKEN 拿不到，所以这个脚本只在本地跑，不进工作流。
#
# 用法：
#   scripts/project-sync.sh                # 对账（幂等，可重复执行）
#   scripts/project-sync.sh --dry-run      # 只读：报告将新增/改动/删除什么
#   scripts/project-sync.sh --prune        # 同时删掉声明里已不存在的条目
#   scripts/project-sync.sh --title "..."  # 另起一个项目
set -euo pipefail

OWNER=${IMAGE_OWNER:-yingquelou}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
# 用相对路径：Windows 上 jq 是原生程序，拿不到 MSYS 的 /e/... 形式
cd "$ROOT"
DECL=".github/roadmap.json"
README_FILE=".github/project-readme.md"
DRY=0
PRUNE=0
TITLE_OVERRIDE=""

while [ $# -gt 0 ]; do
    case "$1" in
        --title)   TITLE_OVERRIDE=$2; shift 2 ;;
        --owner)   OWNER=$2; shift 2 ;;
        --decl)    DECL=$2; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        --prune)   PRUNE=1; shift ;;
        -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *)         echo "未知参数：$1" >&2; exit 2 ;;
    esac
done

[ -f "$DECL" ] || { echo "找不到路线声明：$DECL" >&2; exit 2; }
jq -e '.items | type == "array"' "$DECL" >/dev/null \
    || { echo "路线声明格式不对（缺 items 数组）：$DECL" >&2; exit 2; }

TITLE=${TITLE_OVERRIDE:-$(jq -r '.title' "$DECL")}
SHORT=$(jq -r '.short_description // ""' "$DECL")
README_TEXT=""
[ -f "$README_FILE" ] && README_TEXT=$(cat "$README_FILE")

log()  { printf '[project] %s\n' "$*"; }
note() { printf '           %s\n' "$*"; }

gql() { gh api graphql "$@"; }

# 1) 找到 project：先按现标题，再按历史标题就地改名（按标题找项目的逻辑一旦对不上
#    就会新建一个空项目，旧项目变残留，所以改名必须先于创建）
number=$(gh project list --owner "$OWNER" --format json --limit 100 \
    --jq ".projects[] | select(.title == \"$TITLE\") | .number" | head -1)

if [ -z "$number" ]; then
    while read -r legacy; do
        [ -n "$legacy" ] || continue
        old=$(gh project list --owner "$OWNER" --format json --limit 100 \
            --jq ".projects[] | select(.title == \"$legacy\") | .number" | head -1)
        [ -n "$old" ] || continue
        if [ "$DRY" = "1" ]; then
            note "DRY: 项目改名 #$old「$legacy」→「$TITLE」"
        else
            gh project edit "$old" --owner "$OWNER" --title "$TITLE" >/dev/null
            log "项目改名：#$old「$legacy」→「$TITLE」"
        fi
        number=$old
        break
    done < <(jq -r '.legacy_titles[]?' "$DECL")
fi

if [ -z "$number" ]; then
    log "创建 project：$TITLE"
    if [ "$DRY" = "1" ]; then
        note "DRY: gh project create --owner $OWNER --title $TITLE"
        note "（项目不存在，后续对账无法演练）"
        exit 0
    fi
    number=$(gh project create --owner "$OWNER" --title "$TITLE" --format json --jq '.number')
    log "已创建 #$number"
else
    log "复用已有 project：#$number"
fi

# 2) 关联仓库（一个 project 挂多个仓库，是「同一体系」的可见表示）
while read -r repo; do
    [ -n "$repo" ] || continue
    full="$OWNER/$repo"
    if [ "$DRY" = "1" ]; then
        note "DRY: 关联仓库 $full"
    elif gh project link "$number" --owner "$OWNER" --repo "$full" 2>/dev/null; then
        log "关联仓库 $full"
    else
        log "仓库 $full 已关联（或无需再关联）"
    fi
done < <(jq -r '.repos[]?' "$DECL")

# 3) 读回现状：项目 id、Status 字段与选项、既有条目
meta=$(gql -f query='
query($owner: String!, $num: Int!) {
  user(login: $owner) {
    projectV2(number: $num) {
      id
      fields(first: 50) { nodes {
        __typename
        ... on ProjectV2SingleSelectField { id name options { id name } }
      } }
      items(first: 100) { nodes {
        id
        content { __typename ... on DraftIssue { id title body } }
        fieldValues(first: 20) { nodes {
          __typename
          ... on ProjectV2ItemFieldSingleSelectValue { name
            field { ... on ProjectV2SingleSelectField { name } } }
        } }
      } }
    }
  }
}' -f owner="$OWNER" -F num="$number")

project_id=$(jq -r '.data.user.projectV2.id' <<<"$meta")
status_field=$(jq -r '.data.user.projectV2.fields.nodes[]? | select(.name == "Status") | .id' <<<"$meta")

status_option() {
    jq -r --arg n "$1" '.data.user.projectV2.fields.nodes[]?
        | select(.name == "Status") | .options[]?
        | select(.name == $n) | .id' <<<"$meta" | head -1
}

# 既有条目：标题 → project item id / draft issue id / 当前 Status
item_field() {  # item_field <标题> <item|draft|status>
    local key=$2
    case "$key" in
        item)   jq -r --arg t "$1" '.data.user.projectV2.items.nodes[]?
                    | select(.content.__typename == "DraftIssue" and .content.title == $t)
                    | .id' <<<"$meta" | head -1 ;;
        draft)  jq -r --arg t "$1" '.data.user.projectV2.items.nodes[]?
                    | select(.content.__typename == "DraftIssue" and .content.title == $t)
                    | .content.id' <<<"$meta" | head -1 ;;
        body)   jq -r --arg t "$1" '.data.user.projectV2.items.nodes[]?
                    | select(.content.__typename == "DraftIssue" and .content.title == $t)
                    | .content.body // ""' <<<"$meta" | head -1 ;;
        status) jq -r --arg t "$1" '[.data.user.projectV2.items.nodes[]?
                    | select(.content.__typename == "DraftIssue" and .content.title == $t)
                    | .fieldValues.nodes[]?
                    | select(.field.name == "Status") | .name] | first // ""' <<<"$meta" ;;
    esac
}

# 4) 渲染顶部说明（readme 与 shortDescription 每次都整体覆盖，声明即真相）
if [ "$DRY" = "1" ]; then
    note "DRY: 写项目说明（readme ${#README_TEXT} 字符、shortDescription ${#SHORT} 字符）"
else
    gql -f query='
mutation($pid: ID!, $readme: String!, $short: String!) {
  updateProjectV2(input: {projectId: $pid, readme: $readme, shortDescription: $short}) {
    projectV2 { id }
  }
}' -f pid="$project_id" -f readme="$README_TEXT" -f short="$SHORT" >/dev/null
    log "项目说明已更新"
fi

# 5) 路线条目：按标题幂等对账（补建 / 改正文 / 校状态）
added=0; updated=0; kept=0
while IFS=$'\t' read -r idx title status body; do
    opt=$(status_option "$status")
    [ -n "$opt" ] || { echo "未知状态「$status」（声明第 $((idx+1)) 条）：$title" >&2; exit 2; }

    item_id=$(item_field "$title" item)
    draft_id=$(item_field "$title" draft)

    if [ -z "$item_id" ]; then
        if [ "$DRY" = "1" ]; then
            note "DRY: 新增「$title」[$status]"
            added=$((added + 1))
            continue          # 新建已含状态，不再重复报一条
        fi
        res=$(gql -f query='
mutation($pid: ID!, $title: String!, $body: String!) {
  addProjectV2DraftIssue(input: {projectId: $pid, title: $title, body: $body}) {
    projectItem { id content { ... on DraftIssue { id } } }
  }
}' -f pid="$project_id" -f title="$title" -f body="$body")
        item_id=$(jq -r '.data.addProjectV2DraftIssue.projectItem.id' <<<"$res")
        draft_id=$(jq -r '.data.addProjectV2DraftIssue.projectItem.content.id' <<<"$res")
        log "新增条目：$title"
        added=$((added + 1))
    elif [ "$(item_field "$title" body)" = "$body" ]; then
        updated=$((updated + 1))   # 正文没变，不算改动
    elif [ "$DRY" = "1" ]; then
        note "DRY: 更新正文「$title」"
    else
        gql -f query='
mutation($id: ID!, $title: String!, $body: String!) {
  updateProjectV2DraftIssue(input: {draftIssueId: $id, title: $title, body: $body}) {
    draftIssue { id }
  }
}' -f id="$draft_id" -f title="$title" -f body="$body" >/dev/null
        log "更新正文：$title"
        updated=$((updated + 1))
    fi

    cur=$(item_field "$title" status)
    if [ "$cur" = "$status" ]; then
        kept=$((kept + 1))
    elif [ "$DRY" = "1" ]; then
        note "DRY: 状态 ${cur:-（未设）} → $status：$title"
    else
        gql -f query='
mutation($pid: ID!, $item: ID!, $field: ID!, $opt: String!) {
  updateProjectV2ItemFieldValue(input: {
    projectId: $pid, itemId: $item, fieldId: $field,
    value: {singleSelectOptionId: $opt}
  }) { projectV2Item { id } }
}' -f pid="$project_id" -f item="$item_id" -f field="$status_field" -f opt="$opt" >/dev/null
        log "状态 ${cur:-（未设）} → $status：$title"
    fi
done < <(jq -r '.items | to_entries[]
    | [.key, .value.title, .value.status, (.value.body // "")] | @tsv' "$DECL")

log "条目：新增 $added、正文已一致 $updated、状态已一致 $kept"

# 6) 清理：声明里没有的条目（只动草稿条目，挂在真实 issue 上的项目条目一律不碰）
if [ "$PRUNE" = "1" ]; then
    while IFS=$'\t' read -r iid ititle; do
        [ -n "$iid" ] || continue
        if jq -e --arg t "$ititle" '[.items[] | select(.title == $t)] | length > 0' "$DECL" >/dev/null; then
            continue
        fi
        if [ "$DRY" = "1" ]; then
            note "DRY: 删除条目「$ititle」"
        else
            gql -f query='
mutation($pid: ID!, $item: ID!) {
  deleteProjectV2Item(input: {projectId: $pid, itemId: $item}) { deletedItemId }
}' -f pid="$project_id" -f item="$iid" >/dev/null
            log "删除条目：$ititle"
        fi
    done < <(jq -r '.data.user.projectV2.items.nodes[]?
        | select(.content.__typename == "DraftIssue")
        | [.id, .content.title] | @tsv' <<<"$meta")
else
    stale=$(jq -r --slurpfile d "$DECL" '.data.user.projectV2.items.nodes[]?
        | select(.content.__typename == "DraftIssue")
        | . as $it
        | select([$d[0].items[].title] | index($it.content.title) | not)
        | "「" + $it.content.title + "」"' <<<"$meta" | tr '\n' ' ')
    [ -n "$stale" ] && log "声明里没有的条目：$stale（加 --prune 才删）"
fi

# 7) 视图：路线看板（BOARD 默认按 Status 分组），已有同名视图则跳过
view=$(gql -f query='
query($pid: ID!) {
  node(id: $pid) { ... on ProjectV2 { views(first: 20) { nodes { id name } } } }
}' -f pid="$project_id" | jq -r '.data.node.views.nodes[]? | select(.name == "路线") | .id' | head -1)
if [ -n "$view" ]; then
    log "视图已存在：路线"
elif [ "$DRY" = "1" ]; then
    note "DRY: 新建视图「路线」（BOARD，按 Status 分组）"
else
    gql -f query='
mutation($pid: ID!) {
  createProjectV2View(input: {projectId: $pid, name: "路线", layout: BOARD_LAYOUT}) {
    projectV2View { id name }
  }
}' -f pid="$project_id" >/dev/null
    log "新建视图：路线"
fi

log "完成：https://github.com/users/$OWNER/projects/$number"
