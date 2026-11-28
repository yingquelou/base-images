"""发行版 spec 的自动发现。

`specs/` 下每个模块导出一个 `SPEC`，新增发行版只需要新建一个文件，不需要在任何
清单里登记。发现失败（循环导入、命名错误、重名）会直接报错，避免静默少构建。
"""

import importlib
import pkgutil

from ..api import Spec, die


def load_specs():
    found = []
    for info in sorted(pkgutil.iter_modules(__path__), key=lambda item: item.name):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module("%s.%s" % (__name__, info.name))
        spec = getattr(module, "SPEC", None)
        if spec is None:
            die("%s 没有导出 SPEC（specs/ 下的每个模块都必须导出 Spec 实例）"
                % module.__name__)
        if not isinstance(spec, Spec):
            die("%s.SPEC 不是 buildplan.api.Spec 实例" % module.__name__)
        found.append(spec)

    if not found:
        die("specs/ 下没有发现任何发行版 spec")

    names = [spec.name for spec in found]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        die("发行版重名：%s（specs/ 下每个发行版只能有一个文件）" % " ".join(duplicates))

    found.sort(key=lambda spec: (spec.order, spec.name))
    return found
