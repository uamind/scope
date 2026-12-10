"""浏览器供给层（计划书 §3.1 五层结构 / §3.2 文件清单）。

分层与调用方向（单向，禁止反向 import）：

```text
types.py       数据契约（无 IO，无依赖）
candidates.py  ① 探测层：三平台候选枚举（IO，可注入假目录树）
validate.py    ② 判定层：八道闸门（本地 IO + 注入式外部查询）
resolve.py     ② 判定层：打分排序 + 唯一选择（纯函数，零 IO）
manifest.py    ③ 清单层：manifest.json（T3）
lock.py        ③ 清单层：browsers.lock.json（T3）
download/extract/install.py  ④ 获取层：子进程执行（T4）
api.py         ⑤ 接线层：status/current_executable/... 兼容壳（T2）
```

对外公开入口的**最终**形状（计划书 §3.2）只有五个：`status()` /
`current_executable()` / `install()` / `verify()` / `forget()`。本文件当前
只导出 T1 已落地的探测与判定面——manifest/install/api 属于 T3/T4/T2，
在它们落地前不提供同名的空壳函数：假接口比没有接口更危险（调用点会以为
「已经接好了」）。

import 期约束：本包 import **不做任何 IO**（不扫目录、不读注册表、不 fork），
因此可以被启动链路安全地顶层 import；真正的探测发生在函数调用里。
"""

from __future__ import annotations

from . import candidates, resolve, types, validate
from .candidates import ProbeEnv, enumerate_all, enumerate_candidates, make_env
from .resolve import (
    EngineSelection,
    ProvisionReport,
    explain_missing,
    rank,
    resolve_all,
    select,
    selection_for,
    sort_key,
)
from .types import (
    ENGINES,
    ENGINE_CHROMIUM,
    ENGINE_FIREFOX,
    SOURCE_CUSTOM_ENV,
    SOURCE_CUSTOM_INI,
    SOURCE_LEGACY_BUNDLED,
    SOURCE_MANAGED,
    SOURCE_PLAYWRIGHT_CACHE,
    SOURCE_SYSTEM,
    BrowserCandidate,
    HostInfo,
    host_info,
)
from .validate import (
    DEFAULT_GATES,
    GATE_ORDER,
    GateResult,
    validate_candidate,
    validate_candidates,
    validate_probe,
    validate_version,
)

__all__ = [
    "DEFAULT_GATES",
    "ENGINES",
    "ENGINE_CHROMIUM",
    "ENGINE_FIREFOX",
    "GATE_ORDER",
    "PUBLIC_ENTRYPOINTS",
    "SOURCES",
    "SOURCE_CUSTOM_ENV",
    "SOURCE_CUSTOM_INI",
    "SOURCE_LEGACY_BUNDLED",
    "SOURCE_MANAGED",
    "SOURCE_PLAYWRIGHT_CACHE",
    "SOURCE_SYSTEM",
    "BrowserCandidate",
    "EngineSelection",
    "GateResult",
    "HostInfo",
    "ProbeEnv",
    "ProvisionReport",
    "candidates",
    "enumerate_all",
    "enumerate_candidates",
    "explain_missing",
    "host_info",
    "make_env",
    "rank",
    "resolve",
    "resolve_all",
    "select",
    "selection_for",
    "sort_key",
    "types",
    "validate",
    "validate_candidate",
    "validate_candidates",
    "validate_probe",
    "validate_version",
]

#: 计划书 §3.2 规定的五个对外入口（T2 补 `status`/`current_executable`，
#: T4 补 `install`/`verify`/`forget`）。列在这里是为了让接线与契约测试有
#: 一处可引用的常量，而不是散落在计划书里。
PUBLIC_ENTRYPOINTS: tuple[str, ...] = (
    "status",
    "current_executable",
    "install",
    "verify",
    "forget",
)

#: 来源全集（`SOURCES` 由 types 定义，这里显式再导出一次避免调用点 import 到内部名）。
SOURCES: tuple[str, ...] = types.SOURCES
