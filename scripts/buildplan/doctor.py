"""`--doctor`：在提交/推送之前对每个发行版做一遍自检。

检查项刻意只覆盖“加错文件”这一类问题，不出网的东西尽量本地判定：

1. spec 声明的构建入口存在（`{builder}` 按该发行版第一个构建器展开）；
2. 套件清单能读出来（走构建脚本的 `LIST_SUITES`，等于验证了脚本自述能力）；
3. 首个现代套件的官方架构能解析（网络问题只报 FAIL，不抛栈）。

任何一项失败都以非零码退出，便于在 CI 或本地 pre-push 里卡住。
"""

import os

from . import api
from .api import ROOT


def _check_scripts(spec):
    ok = True
    builder = spec.builders[0] if spec.builders else ""
    for script in sorted({item.script for item in spec.variants if item.script}):
        path = os.path.join(ROOT, script.format(builder=builder))
        exists = os.path.isfile(path)
        print("    script  %-40s %s" % (script.format(builder=builder),
                                        "OK" if exists else "MISSING"))
        ok = ok and exists
    return ok


def _check_targets(spec):
    try:
        targets = spec.enumerate(spec.builders[0] if spec.builders else "", [])
    except SystemExit:
        print("    suites  %-40s FAIL（读取套件清单时退出）" % "")
        return False
    except Exception as exc:  # noqa: BLE001 - 自检要报出原因而不是抛栈
        print("    suites  %-40s FAIL（%s）" % ("", exc))
        return False

    suites = sorted({item.suite for item in targets})
    if not suites:
        print("    suites  %-40s FAIL（没有解析到任何套件）" % "")
        return False
    print("    suites  %-40s OK（%d 个：%s%s）"
          % ("", len(suites), " ".join(suites[:6]), " …" if len(suites) > 6 else ""))

    modern = [item for item in targets if item.modern] or targets
    probe = modern[0]
    try:
        arches = spec.arches_for(probe.suite, probe.modern)
    except Exception as exc:  # noqa: BLE001
        print("    arches  %-40s FAIL（%s）" % (probe.suite, exc))
        return False
    if not arches:
        print("    arches  %-40s FAIL（解析不到官方架构）" % probe.suite)
        return False
    print("    arches  %-40s OK（%d 个：%s）"
          % (probe.suite, len(arches), " ".join(arches)))
    return True


def run(specs):
    print("发行版自检（specs/ 自动发现）")
    failed = []
    for spec in specs:
        print("  %s（order=%d，variant=%s，builder=%s）"
              % (spec.name, spec.order, "/".join(dict.fromkeys(spec.variant_names)),
                 "/".join(spec.builders) or "-"))
        ok = _check_scripts(spec)
        ok = _check_targets(spec) and ok
        if not ok:
            failed.append(spec.name)
    if failed:
        print("\nFAIL: %s" % " ".join(failed))
        return 1
    print("\n全部通过（%d 个发行版）" % len(specs))
    return 0
