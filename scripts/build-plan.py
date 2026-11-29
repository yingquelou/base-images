"""四元组构建计划的 CLI。

实现全在 `scripts/buildplan/`：引擎负责通用解析，`specs/` 下每个发行版一个文件。
新增发行版 = 加一个 spec 文件；新增变体 = 改该发行版的 VARIANTS。详见 docs/extending.md。
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from buildplan import doctor, engine  # noqa: E402
from buildplan.api import DEFAULT_MAX_JOBS  # noqa: E402
from buildplan.specs import load_specs  # noqa: E402


def main(argv):
    specs = load_specs()
    builders = engine.builder_choices(specs)
    parser = argparse.ArgumentParser(
        description="按四元组（distro-suite-arch-variant）解析构建范围",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--distro", default="",
                        help="发行版，留空=全部（当前取值见 --list-distros）")
    parser.add_argument("--suite", default="",
                        help="套件/版本，可写 suite 或 distro:suite，留空=该发行版全部"
                             "（Alpine 留空=官方最新稳定版）")
    parser.add_argument("--arch", default="", help="架构，留空=官方该套件的全部架构")
    parser.add_argument("--variant", default="",
                        help="基础镜像变体（rootfs/minirootfs），留空=全部；"
                             "gcc/python 等派生变体在下游仓库构建")
    parser.add_argument("--builder", default=engine.default_builder(specs), choices=builders,
                        help="rootfs 变体的构建器（不改变四元组，只换实现）；"
                             "可选值来自各发行版 spec 的 builders 声明")
    parser.add_argument("--reuse", default="auto", choices=["auto", "always", "never"],
                        help="是否把已发布索引里的其他架构合并回来：auto=只在只重建部分架构时"
                             "合并（默认）；always/never 用于特殊场景兜底")
    parser.add_argument("--github-output", action="store_true",
                        help="把矩阵写入 $GITHUB_OUTPUT")
    parser.add_argument("--manifest", nargs="?", const="-", default=None, metavar="PATH",
                        help="输出给下游仓库的 JSON 清单（省略路径=stdout），"
                             "只描述基础镜像，不含 gcc/python 等派生变体")
    parser.add_argument("--list-distros", action="store_true",
                        help="列出已注册的发行版/变体/管线后退出")
    parser.add_argument("--list-packages", action="store_true",
                        help="只打印包名（每个发行版一行），给 registry-gc 之类用")
    parser.add_argument("--doctor", action="store_true",
                        help="对每个发行版自检：构建入口存在、套件清单可读、官方架构可解析")
    parser.add_argument("--confirm", action="store_true",
                        help="确认本次计划超过 --max-jobs 阈值")
    env_max = os.environ.get("MAX_JOBS", "").strip()
    parser.add_argument("--max-jobs",
                        type=int,
                        default=int(env_max) if env_max.isdigit() else DEFAULT_MAX_JOBS,
                        help="大范围护栏：任务数超过该值需要 --confirm（默认 %d）" % DEFAULT_MAX_JOBS)
    args = parser.parse_args(argv)

    if args.list_packages:
        for spec in specs:
            print(spec.name)
        return 0
    if args.list_distros:
        return engine.list_distros(specs)
    if args.doctor:
        return doctor.run(specs)
    return engine.run(specs, args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
