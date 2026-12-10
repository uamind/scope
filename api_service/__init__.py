"""SCOPE 对外 API 服务包（FastAPI 单 worker，计划书 3.3 节）。

本包是"对外 HTTP 能力"的唯一边界：GUI 既有行为完全不变，服务进程与 GUI
进程互不依赖。包内模块的分工：

- `config`：`APISettings`（环境变量优先，路径复用 `libs.logtools`）；
- `models`：统一响应信封、请求/响应模型与 RFC3339 时间工具；
- `errors`：`ApiError` 与全局异常处理器使用的错误码映射；
- `storage`：SQLite（WAL）建表、迁移与仓储函数；
- `auth`：token 校验、scopes 与首次启动引导；
- `ratelimit`：内存令牌桶（token + IP 维度）；
- `main`：FastAPI app 工厂、请求追踪中间件与全局异常处理器；
- `routers/`：`meta`（健康检查/版本/能力）+ `tasks`/`resources` 空壳路由。

依赖方向铁律（计划书 3.4 节）：本包不得 import PySide6，也不得 import
`libs.KunScan`；只允许复用 `libs` 下的无 GUI 依赖模块（`logtools`、
`browser_paths`、`device_config` 等）。

本包只导出包级常量；具体符号请从对应子模块 import，避免 import 期副作用。
"""
