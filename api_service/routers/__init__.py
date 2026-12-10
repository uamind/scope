"""API 路由包：按计划书 3.3 节拆分 meta / tasks / resources。

路由约定（计划书 5.4 节）：每个端点必须有中文 `summary` 与 `description`
（何时用 / 前置条件 / 副作用 / 耗时量级），因为端点描述是给 AI 读的。
"""

from __future__ import annotations

from api_service.routers import meta, resources, tasks

__all__ = ["meta", "resources", "tasks"]
