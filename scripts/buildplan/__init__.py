"""四元组构建计划的解析层。

- `api.py`      公共类型（Spec/Variant/Target）与工具（套件清单、官方架构、别名）
- `engine.py`   通用解析：过滤、护栏、矩阵、清单
- `specs/`      一发行版一文件，自动发现；新增发行版不需要登记

面向人的入口仍然是 `scripts/build-plan.py`。
"""
