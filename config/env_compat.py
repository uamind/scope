"""SCOPE 环境变量兼容层（品牌改名过渡期，计划书 §5）。

品牌改名后（旧名见 CHANGELOG 的改名条目），线上部署脚本里写死的仍是旧名
`KUNKUN_*`；同时 `libs/` 的三个读点读的也是旧名，而库层本轮零改动。这里在
`config.configs` 导入时做一次双向补齐，让新旧两个名字等价：

除三个 `SCOPE_BROWSER_` 开关外，本轮浏览器供给计划书 §8.2 追加两对**路径**别名：
`SCOPE_BROWSER_CHROME_PATH` ↔ `KUNKUN_CHROME_PATH`、
`SCOPE_BROWSER_FIREFOX_PATH` ↔ `KUNKUN_FIREFOX_PATH`。改名前的部署脚本里
`KUNKUN_CHROME_PATH` 写死很常见，补齐后 `browser_provision` 的新读点也能读到。

规则：

1. 只设旧名 → 把值回填到新名，并打一条迁移提示（旧名本轮仍生效）；
2. 只设新名 → 把值回填到旧名（不告警），`libs/` 的旧读点因此读到新值；
3. 两边都有值 → 以新名为准，用新值覆盖旧名；
4. 幂等：值已经相等就不写入、不重复告警，重复调用安全。

已知边界：直接 `import libs.xxx` 而不先 `import config` 的裸脚本不经过本层，只认
旧名；这类脚本列入 docs/plans/2026-11-26-scope-rename.md §13 backlog。
"""

from __future__ import annotations

import os
from collections.abc import Callable, MutableMapping

#: (新名, 旧名) 对照表：新名优先，旧名在过渡窗口内仍生效。
ENV_ALIASES: tuple[tuple[str, str], ...] = (
    ("SCOPE_BROWSER_DRIVER", "KUNKUN_BROWSER_DRIVER"),
    ("SCOPE_BROWSER_PROBE", "KUNKUN_BROWSER_PROBE"),
    ("SCOPE_BROWSER_PROBE_TIMEOUT", "KUNKUN_BROWSER_PROBE_TIMEOUT"),
    # 浏览器供给（计划书 §8.2）：显式可执行文件路径，旧名在过渡窗口内仍生效。
    ("SCOPE_BROWSER_CHROME_PATH", "KUNKUN_CHROME_PATH"),
    ("SCOPE_BROWSER_FIREFOX_PATH", "KUNKUN_FIREFOX_PATH"),
)

#: 迁移提示模板（固定文案，便于 grep 验收）。
DEPRECATION_MESSAGE: str = (
    "环境变量 {legacy} 已弃用，请改用 {current}（本轮旧名仍生效）"
)

__all__ = [
    "DEPRECATION_MESSAGE",
    "ENV_ALIASES",
    "install_env_aliases",
    "warn_deprecated_env",
]


def warn_deprecated_env(
    legacy: str,
    current: str,
    *,
    warn: Callable[[str], None] | None = None,
) -> str:
    """打一条迁移提示，返回提示文案。

    `warn` 缺省用 loguru 的 warning（与全仓同一个 logger）；测试可注入收集函数。
    """
    message = DEPRECATION_MESSAGE.format(legacy=legacy, current=current)
    if warn is None:
        # 延迟导入：让 config.configs 的导入期不额外拉起 loguru 的 sink 配置。
        from loguru import logger

        logger.warning(message)
    else:
        warn(message)
    return message


def _has_value(environ: MutableMapping[str, str], name: str) -> bool:
    """变量存在且不是空白才算「已配置」；空白按未配置处理。"""
    value = environ.get(name)
    return value is not None and bool(str(value).strip())


def install_env_aliases(
    env: MutableMapping[str, str] | None = None,
    *,
    warn: Callable[[str], None] | None = None,
) -> list[str]:
    """双向补齐 SCOPE_/KUNKUN_ 环境变量别名，返回触发迁移提示的旧名列表。

    - `env` 缺省为 `os.environ`，测试可传 dict 做纯函数验证。
    - `warn` 缺省用 loguru warning，传 `lambda _: None` 可静默。
    - 幂等：新旧值已相等时不写入、不告警。
    """
    environ = os.environ if env is None else env
    deprecated: list[str] = []

    for current, legacy in ENV_ALIASES:
        if _has_value(environ, current):
            # 新名优先：用新值覆盖旧名，让 libs/ 的旧读点读到同一值。
            if environ.get(legacy) != environ[current]:
                environ[legacy] = environ[current]
            continue

        if not _has_value(environ, legacy):
            continue

        # 只设了旧名：回填新名，并提示一次迁移。
        environ[current] = environ[legacy]
        deprecated.append(legacy)
        warn_deprecated_env(legacy, current, warn=warn)

    return deprecated
