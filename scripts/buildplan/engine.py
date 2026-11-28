"""四元组解析引擎。

输入是 `specs/` 自动发现的发行版声明，输出是：

- 人类可读的构建计划（stdout / Actions run summary）
- 两条 Actions 矩阵（rootfs / alpine 管线）
- 给下游派生仓库的基础镜像清单（`--manifest`）

这里不出现任何具体发行版的名字 —— 发行版之间的差异全部由 `Spec` 描述。
"""

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import api
from .api import DEFAULT_MAX_JOBS, die, tokens, warn
from .platforms import platform_string


# ---------------------------------------------------------------- 目标宇宙
def distro_names(specs):
    return [spec.name for spec in specs]


def wanted_distros(specs, value):
    requested = tokens(value)
    known = distro_names(specs)
    if not requested:
        return list(known)
    unknown = [item for item in requested if item not in known]
    if unknown:
        die("未知发行版：%s（可选：%s）" % (" ".join(unknown), " ".join(known)))
    return [name for name in known if name in requested]


def universe(specs, builder, suite_tokens, distros):
    """只枚举选中的发行版：没选 alpine 时不该因为 dl-cdn 抽风而失败。"""
    selected = []
    for spec in specs:
        if spec.name in distros:
            selected += spec.enumerate(builder, suite_tokens)
    return selected


# ---------------------------------------------------------------- 过滤
def match_suite(target, token):
    distro, _, suite = token.partition(":")
    if suite:
        candidate = suite
        if target.distro != distro:
            return False
    else:
        candidate = token
    return candidate == target.suite or candidate in target.aliases


def filter_suites(entries, suite_tokens):
    if not suite_tokens:
        return entries
    kept = [item for item in entries if any(match_suite(item, tok) for tok in suite_tokens)]
    if kept:
        return kept
    names = sorted({"%s:%s" % (item.distro, item.suite) for item in entries})
    die("套件过滤没有匹配到任何目标：%s\n可选值（%d 个）：%s"
        % (" ".join(suite_tokens), len(names), " ".join(names)))


def builder_choices(specs):
    """--builder 的可选值：所有 spec 登记的实现集合，新发行版带新构建器时自动出现。"""
    choices = []
    for spec in specs:
        for name in spec.builders:
            if name not in choices:
                choices.append(name)
    return choices


def default_builder(specs):
    choices = builder_choices(specs)
    return "debootstrap" if "debootstrap" in choices else (choices[0] if choices else "")


def all_variants(specs):
    return sorted({name for spec in specs for name in spec.variant_names})


def check_variants(specs, variant_tokens):
    """在枚举目标之前先校验变体名：写错/传了派生变体时立刻失败，不去请求官方源。"""
    if not variant_tokens:
        return
    known = set(all_variants(specs))
    unknown = [item for item in variant_tokens if item not in known]
    if unknown:
        # gcc/python 这类派生变体归下游仓库：不在这里静默接受，也不报成“写错了”
        die("本仓库不构建这些变体：%s\n本仓库的基本镜像变体只有：%s\n"
            "gcc、python 这类派生镜像由下游仓库基于本仓库的镜像构建（契约见 "
            "docs/derivatives.md），用 --manifest 取基础镜像引用。"
            % (" ".join(unknown), " ".join(all_variants(specs))))


def filter_variants(specs, entries, variant_tokens):
    if not variant_tokens:
        return entries
    kept = [item for item in entries if item.variant in variant_tokens]
    if not kept:
        die("变体过滤 %s 与所选套件没有交集；可用的变体：%s"
            % (" ".join(variant_tokens),
               " ".join(sorted({item.variant for item in entries}))))
    return kept


# ---------------------------------------------------------------- 架构
def resolve_arrays(specs_by_name, entries, explicit_suites):
    """给每个目标填上官方架构集合；解析失败的套件按是否被点名区别处理。"""
    resolved = []
    for item in entries:
        if item.fixed_arches:
            arches = list(item.fixed_arches)
        else:
            arches = specs_by_name[item.distro].arches_for(item.suite, item.modern)
            if arches is None:
                if item.pipeline == "alpine":
                    detail = ("%s %s 的官方架构解析失败（官方发布源不可达或该版本已下架）"
                              % (item.distro, item.suite))
                else:
                    detail = ("%s/%s 的官方架构解析失败（发行版归档源不可达？）"
                              % (item.distro, item.suite))
                if explicit_suites:
                    die(detail)
                warn("跳过 %s/%s：官方架构解析失败" % (item.distro, item.suite))
                continue
        item.official = list(arches)
        resolved.append(item)
    return resolved


def filter_arches(entries, arch_tokens):
    if not arch_tokens:
        for item in entries:
            # 下载型变体（Alpine minirootfs）未指定架构时把枚举交给发布脚本在下载前现查，
            # 计划阶段的探测只用于展示，不当作构建依据
            item.build = [] if item.defer_arches else list(item.official)
        return entries

    known = sorted({arch for item in entries for arch in item.official})
    unknown = [item for item in arch_tokens if item not in known]
    if unknown:
        die("所选套件没有这些架构：%s\n可用架构：%s"
            % (" ".join(unknown), " ".join(known)))

    kept = []
    for item in entries:
        build = [arch for arch in item.official if arch in arch_tokens]
        if not build:
            warn("%s/%s 没有 %s，跳过该套件"
                 % (item.distro, item.suite, " ".join(arch_tokens)))
            continue
        item.build = build
        kept.append(item)
    if not kept:
        die("架构过滤 %s 与所选套件没有交集" % " ".join(arch_tokens))
    return kept


# ---------------------------------------------------------------- 别名（latest/lts）
def promote_targets(specs, entries):
    """只给本次真的构建到的套件生成别名，避免每天几次“目标不存在”的空操作。"""
    built = {(item.distro, item.suite) for item in entries if item.pipeline == "rootfs"}
    if not built:
        return "", ""
    latest = []
    lts = []
    for spec in specs:
        if spec.promote is None or not any(d == spec.name for d, _ in built):
            continue
        spec_latest, spec_lts = spec.promote(built)
        latest += spec_latest
        lts += spec_lts
    return " ".join(latest), " ".join(lts)


# ---------------------------------------------------------------- 输出
def job_name(spec, item):
    suffix = "" if item.variant == spec.default_variant else "@" + item.variant
    return "%s/%s%s" % (item.distro, item.suite, suffix)


def matrix_entry(spec, item, reuse_mode="auto"):
    if reuse_mode == "never":
        reuse = False
    elif reuse_mode == "always":
        reuse = True
    else:
        # 只重建部分架构时必须把已发布的其余架构并回来，否则标签会丢掉平台；
        # build 为空表示“交给构建脚本按官方全集枚举”，不属于增量场景
        reuse = bool(item.build) and item.build != item.official

    data = {
        "name": job_name(spec, item),
        "distro": item.distro,
        "suite": item.suite,
        "variant": item.variant,
        "kind": item.kind,
        "script": item.script,
        "builder": item.builder,
        "build": " ".join(item.build),
        "official": " ".join(item.official),
        "reuse": reuse,
    }
    deps = " ".join(dict.fromkeys(spec.ci_packages))
    if deps:
        # 发行版自带的 CI 系统包（例如自己的 keyring），工作流按矩阵安装，不用改 yml
        data["deps"] = deps
    if item.pipeline == "alpine":
        # 下载型管线按版本取官方 tarball，工作流用 version 而不是 suite 字段
        data["version"] = item.suite
    if item.platforms:
        data["platforms"] = item.platforms
    return data


def describe(specs_by_name, entries, reuse_mode="auto"):
    lines = []
    for item in entries:
        spec = specs_by_name[item.distro]
        extra = []
        if item.kind == "ancient":
            extra.append("远古构建器")
        if item.variant != spec.default_variant:
            extra.append("变体 %s" % item.variant)
        arches = " ".join(item.build)
        if not item.build:
            arches = "官方 %d 个架构" % len(item.official)
            extra.append("架构交给构建脚本现查")
        elif item.build != item.official:
            if reuse_mode == "never":
                extra.append("官方 %d 个架构，本次只构建 %d 个（标签上其余平台会被覆盖）"
                             % (len(item.official), len(item.build)))
            else:
                extra.append("官方 %d 个架构，本次只构建 %d 个（增量合并已有索引）"
                             % (len(item.official), len(item.build)))
        lines.append("  %-28s %-34s %s%s"
                     % (job_name(spec, item), arches, item.script,
                        ("  [%s]" % "；".join(extra)) if extra else ""))
    return lines


def image_ref(item, registry, owner):
    """发布后的完整镜像引用（与 publish-*.sh 的命名一致，由变体模板决定）。"""
    return "%s/%s/%s" % (registry, owner,
                         item.image.format(distro=item.distro, suite=item.suite))


def catalog_entries(specs, builder):
    """全部发行版 × 全部套件 × 全部变体，带官方架构——清单的内容。

    清单是「已发布目录」，不是「本次构建了什么」。下游拿清单是为了知道自己能基于哪些
    底座构建；如果它随上游某次运行的过滤条件收窄，下游就会莫名其妙少一半选项（实测：
    上游只跑过 alpine 的一次运行产出的清单里没有 debian，下游的 deb 构建直接失败）。
    因此这里不看 `--distro/--suite/--variant/--arch`，只受 builder 影响。

    解析失败的套件只警告并跳过：清单是目录，个别归档源抖一下不该让整份清单失败。

    66 个套件逐个串行请求 Release 要两分钟，所以这里按目标并行（只影响清单路径，
    计划表里的矩阵仍走串行的 resolve_arrays）。
    """
    specs_by_name = {spec.name: spec for spec in specs}
    entries = universe(specs, builder, [], [spec.name for spec in specs])

    def fetch(item):
        if item.fixed_arches:
            return item, list(item.fixed_arches)
        return item, specs_by_name[item.distro].arches_for(item.suite, item.modern)

    resolved = []
    with ThreadPoolExecutor(max_workers=16) as pool:
        for item, arches in pool.map(fetch, entries):
            if arches is None:
                warn("清单里跳过 %s/%s：官方架构解析失败" % (item.distro, item.suite))
                continue
            item.official = list(arches)
            resolved.append(item)
    return resolved


def build_manifest(specs, entries, latest_targets, lts_targets):
    """给下游仓库（gcc/python 等派生镜像）的机器可读清单。

    下游只需要三件事：某个四元组对应哪个镜像引用、该引用发布过哪些架构、这些架构在
    OCI 索引里是什么平台串。因此这里不做任何“派生变体”的枚举——派生变体的清单属于
    下游仓库自己；`family`（deb/apk）让下游按包管理器族决定安装命令，不必按发行版名
    写死分支，新发行版进同一个族就自动可派生。
    """
    registry = os.environ.get("IMAGE_REGISTRY", "ghcr.io")
    owner = os.environ.get("IMAGE_OWNER", "yingquelou")
    specs_by_name = {spec.name: spec for spec in specs}
    targets = []
    for item in entries:
        tags = [item.suite] + list(item.aliases)
        targets.append({
            "distro": item.distro,
            "family": specs_by_name[item.distro].family,
            "suite": item.suite,
            "variant": item.variant,
            "kind": item.kind,
            "image": image_ref(item, registry, owner),
            "tags": tags,
            "arches": list(item.official),
            # 架构名 → OCI 平台串（amd64→linux/amd64、armhf→linux/arm/v7 …）。
            # 与发布时写进索引的平台串同源（buildplan/platforms.py），下游直接用于 --platform
            "platforms": {arch: platform_string(arch, item.distro)
                          for arch in item.official},
        })
    return {
        "schema": 1,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "registry": "%s/%s" % (registry, owner),
        # 同一个变体名可能对应多条构建入口（Debian 的 rootfs 主线 + 远古套件），去重保序
        "base_variants": {spec.name: list(dict.fromkeys(spec.variant_names)) for spec in specs},
        "targets": targets,
        "aliases": {"latest": latest_targets.split(), "lts": lts_targets.split()},
        "derived": {
            "built_here": False,
            "note": "gcc、python 等派生变体由下游仓库基于 targets 里的 image 构建，"
                    "本仓库不构建、也不在此枚举；契约见 docs/derivatives.md",
        },
    }


def emit_github_output(pairs):
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        warn("没有 GITHUB_OUTPUT，跳过高输出（本地预览模式）")
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in pairs:
            handle.write("%s=%s\n" % (key, value))


def run(specs, args):
    """CLI 的主流程：四维过滤 → 护栏 → 架构解析 → 计划/矩阵/清单。"""
    specs_by_name = {spec.name: spec for spec in specs}
    distros = wanted_distros(specs, args.distro)
    suite_tokens = tokens(args.suite)
    variant_tokens = tokens(args.variant)
    arch_tokens = tokens(args.arch)

    # 点名带发行版前缀的套件时，先确认该发行版在本次范围内，避免静默忽略
    for token in suite_tokens:
        name, _, rest = token.partition(":")
        if rest and name in specs_by_name and name not in distros:
            die("%s 属于 %s，但 --distro 只选了 %s" % (token, name, " ".join(distros)))

    check_variants(specs, variant_tokens)
    entries = universe(specs, args.builder, suite_tokens, distros)
    entries = filter_suites(entries, suite_tokens)
    entries = filter_variants(specs, entries, variant_tokens)

    # 护栏放在解析官方架构之前：任务数只取决于目标个数，先把明显过大的范围挡掉，
    # 免得为了打印一张表去请求 60 多个 Release。
    if len(entries) > args.max_jobs and not args.confirm:
        print("", file=sys.stderr)
        print("计划范围超过护栏（%d > %d 个任务）：" % (len(entries), args.max_jobs),
              file=sys.stderr)
        for item in entries:
            print("  %s/%s%s" % (item.distro, item.suite,
                                 "" if item.variant == specs_by_name[item.distro].default_variant
                                 else "@" + item.variant), file=sys.stderr)
        die("范围过大，请缩小四元组（例如补 --distro/--suite/--arch），"
            "或确需大范围时打开 confirm")

    entries = resolve_arrays(specs_by_name, entries, explicit_suites=bool(suite_tokens))
    if not entries:
        die("没有任何可构建目标（检查 distro/suite/variant 组合）")
    entries = filter_arches(entries, arch_tokens)
    order = {spec.name: index for index, spec in enumerate(specs)}
    entries.sort(key=lambda item: (order[item.distro], item.suite, item.variant))

    # 同一 (distro, suite, variant) 只应该出现一次；重复说明宇宙构造有问题，直接暴露
    seen = set()
    for item in entries:
        key = (item.distro, item.suite, item.variant)
        if key in seen:
            die("目标重复：%s/%s/%s" % key)
        seen.add(key)

    groups = {}
    for item in entries:
        groups.setdefault(item.pipeline, []).append(item)
    unknown = sorted(set(groups) - {"rootfs", "alpine"})
    if unknown:
        die("未知 pipeline：%s（新增管线需要在 .github/workflows/images.yml 里加对应 job）"
            % " ".join(unknown))
    rootfs = groups.get("rootfs", [])
    alpine = groups.get("alpine", [])
    total = len(entries)
    latest_targets, lts_targets = promote_targets(specs, entries)

    notes = ["%s %s" % (spec.name, spec.note) for spec in specs
             if spec.note and spec.name in distros]
    print("构建计划（四元组：distro-suite-arch-variant）")
    print("  范围：distro=%s suite=%s arch=%s variant=%s builder=%s%s"
          % (" ".join(distros) if distros else "all",
             " ".join(suite_tokens) or "all",
             " ".join(arch_tokens) or "all",
             " ".join(variant_tokens) or "all",
             args.builder + ("（%s）" % "；".join(notes) if notes else ""),
             "" if args.reuse == "auto" else " reuse=%s" % args.reuse))
    print("  目标 %d 个（rootfs %d / alpine %d）："
          % (total, len(rootfs), len(alpine)))
    for line in describe(specs_by_name, entries, args.reuse):
        print(line)
    if latest_targets or lts_targets:
        print("  别名：latest=[%s] lts=[%s]" % (latest_targets, lts_targets))

    if args.manifest is not None:
        # 清单始终是全量目录（见 catalog_entries）：下游不该被本次构建范围影响
        catalog = catalog_entries(specs, args.builder)
        cat_latest, cat_lts = promote_targets(specs, catalog)
        payload = build_manifest(specs, catalog, cat_latest, cat_lts)
        text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        if args.manifest == "-":
            print(text, end="")
        else:
            with open(args.manifest, "w", encoding="utf-8") as handle:
                handle.write(text)
            print("清单已写入 %s（%d 个目标，全量目录）"
                  % (args.manifest, len(payload["targets"])))
        # 同时要矩阵时（Actions 的常规用法）继续往下走，避免为了清单再解析一遍官方架构
        if not args.github_output:
            return 0

    def matrix(items):
        if not items:
            # 哨兵条目：矩阵为空时 GitHub 会直接报错，这里给一个不会被执行到的占位
            return json.dumps({"include": [{"name": "noop", "kind": "noop",
                                            "distro": "", "suite": "", "version": "",
                                            "variant": "", "script": "", "build": "",
                                            "official": "", "reuse": False}]},
                              separators=(",", ":"))
        return json.dumps({"include": [matrix_entry(specs_by_name[item.distro], item, args.reuse)
                                       for item in items]},
                          separators=(",", ":"))

    if args.github_output:
        emit_github_output([
            ("rootfs_matrix", matrix(rootfs)),
            ("rootfs_count", str(len(rootfs))),
            ("alpine_matrix", matrix(alpine)),
            ("alpine_count", str(len(alpine))),
            ("latest_targets", latest_targets),
            ("lts_targets", lts_targets),
            ("total", str(total)),
        ])
    else:
        print("\n--json--")
        print(json.dumps({
            "rootfs": [matrix_entry(specs_by_name[item.distro], item, args.reuse)
                       for item in rootfs],
            "alpine": [matrix_entry(specs_by_name[item.distro], item, args.reuse)
                       for item in alpine],
        }, indent=2, ensure_ascii=False))
    return 0


def _unique_variants(spec):
    seen = set()
    for variant in spec.variants:
        if variant.name in seen:
            continue
        seen.add(variant.name)
        yield variant


def list_distros(specs):
    """`--list-distros`：新增/排查发行版时一张表看全。"""
    print("已注册的发行版（specs/ 自动发现）")
    for spec in specs:
        pipelines = sorted({variant.pipeline for variant in spec.variants})
        details = " ".join(
            "%s→%s/%s" % (variant.name, variant.pipeline, variant.kind)
            for variant in _unique_variants(spec))
        print("  %-8s %-14s %s%s"
              % (spec.name, " ".join(pipelines), details,
                 ("  [%s]" % spec.note) if spec.note else ""))
    return 0


__all__ = ["DEFAULT_MAX_JOBS", "run", "list_distros", "wanted_distros",
           "universe", "check_variants", "build_manifest", "image_ref"]
