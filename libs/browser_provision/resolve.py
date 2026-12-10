"""打分排序 + 唯一选择（计划书 §3.3）：**纯函数，零 IO**。

输入是已经过闸门的 `BrowserCandidate` 列表，输出是「选哪一个」+「为什么没有」。
本模块**不允许** import `os`/`pathlib`/任何读写：判定层零 IO 是硬约束
（计划书 §2.3 C1）；宿主架构、候选事实都通过参数注入，测试可以在任意机器上
断言三平台结论。

排序规则（计划书 §3.3，逐条对应 `sort_key`）：

1. 过滤掉闸门未通过的候选（原因保留，供 UI 展示）；
2. 按 `source_rank` 升序：custom_env 1 → custom_ini 2 → managed 3 →
   playwright_cache 4 → system 5 → legacy_bundled 6；
3. 同来源内按 `channel_rank`：stable 0 / unknown 1 / edge 2 / beta 3 / dev 4 /
   legacy 5（后两个取值是给 §4.2 的额外通道补位，见 `types.CHANNEL_RANK`）；
4. 同来源优先 `arch == host_arch`：Rosetta/x86-on-arm 降权但**保留**
   （降权 = 排在同来源的宿主架构候选之后，不是淘汰）；
5. 同分按版本号倒序（新的先用）：`145.0.7632.46` > `145.0` > `rev1509`。
   语义版本与 Playwright 缓存 revision 不互比（版本号缺失的最后）；
6. 以上全同 → 按路径字典序，保证同一台机器每次选择结果一致（可复现）。
   空列表返回 `None` + 每个引擎的「为什么没有」明细（`explain_missing`）。

「为什么没有」的两种口径（都进 API `details.reason` 之外的展示层，不新增错误码）：

- `no_candidate`：一个候选都没枚举到（含 Firefox 不扫系统安装路径的解释）；
- `all_rejected`：有候选但全部被闸门淘汰，逐条列出 `来源 通道 版本 路径：reason（detail）`。
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace

from . import types as bp

__all__ = [
    "SOURCE_MODES",
    "SOURCE_MODE_AUTO",
    "SOURCE_MODE_CUSTOM",
    "SOURCE_MODE_MANAGED",
    "SOURCE_MODE_SYSTEM",
    "EngineSelection",
    "ProvisionReport",
    "allowed_sources_for",
    "arch_penalty",
    "channel_rank",
    "explain_missing",
    "rank",
    "resolve_all",
    "select",
    "selection_for",
    "sort_key",
    "source_rank",
    "version_key",
]

#: `1.2.3` / `145.0.7632.46` 这类点号版本。
_SEMVER_RE = re.compile(r"^\d+(?:\.\d+)*$")
#: Playwright 缓存 revision：`rev1509`。
_REVISION_RE = re.compile(r"^rev(\d+)$", re.IGNORECASE)

#: 版本号里参与比较的段数（超出的截断，缺少的补 0，保证「145.0.1 > 145.0」）。
_VERSION_WIDTH: int = 6

#: 版本排序前缀：语义版本先比、revision 其后、没有版本的最后（升序 = 优先）。
_VERSION_RANK_SEMVER: int = 0
_VERSION_RANK_REVISION: int = 1
_VERSION_RANK_UNKNOWN: int = 2

#: 每个引擎「一个候选都没有」时的解释文案（含 §3.4 的 Firefox 口径）。
_MISSING_HINTS: dict[str, str] = {
    bp.ENGINE_CHROMIUM: (
        "未发现 Chrome / Chromium / Edge：已检查自定义路径（环境变量/ini）、托管安装、"
        "Playwright 缓存、系统安装目录、PATH 与随包遗留"
    ),
    bp.ENGINE_FIREFOX: (
        "未发现可驱动的 Firefox：Firefox 只认应用托管的 Playwright 专用构建，"
        "系统安装的 Firefox 不扫描（Juggler 补丁构建才驱动得了）"
    ),
}

_DEFAULT_MISSING_HINT: str = "未发现可用候选"

# ---------------------------------------------------------------- browserSource
#
# `setting.ini: browserSource`（计划书 §8.1）在运行期的语义：**在排序之前**按来源
# 收窄候选集合。映射与产品口径一一对应：
#
# | browserSource | 允许的来源 |
# |---|---|
# | `auto`（默认） | 不过滤（candidates 全表，兼容旧行为） |
# | `managed` | `managed` + `playwright_cache`（"用应用托管的浏览器"） |
# | `system` | 只允许 `system`（"用我自己装的浏览器"） |
# | `custom` | `custom_env` + `custom_ini`（"我指定路径"） |
#
# 未知取值按 `auto` 处理：配置层已经做过一次白名单校验（§8.1），这里再兜底一次
# 是为了让「手工改了 ini 写错值」退化成默认行为，而不是启动链路直接挂。
SOURCE_MODE_AUTO: str = "auto"
SOURCE_MODE_MANAGED: str = "managed"
SOURCE_MODE_SYSTEM: str = "system"
SOURCE_MODE_CUSTOM: str = "custom"

SOURCE_MODES: dict[str, frozenset[str] | None] = {
    SOURCE_MODE_AUTO: None,
    SOURCE_MODE_MANAGED: frozenset({bp.SOURCE_MANAGED, bp.SOURCE_PLAYWRIGHT_CACHE}),
    SOURCE_MODE_SYSTEM: frozenset({bp.SOURCE_SYSTEM}),
    SOURCE_MODE_CUSTOM: frozenset({bp.SOURCE_CUSTOM_ENV, bp.SOURCE_CUSTOM_INI}),
}


def allowed_sources_for(mode: str | None) -> frozenset[str] | None:
    """`browserSource` → 允许的来源集合；`None` 表示不过滤（auto / 未知值）。

    纯函数、零 IO：调用点（api/CLI/GUI）只需要把 ini 里的字符串原样传进来。
    """
    if not mode:
        return SOURCE_MODES[SOURCE_MODE_AUTO]
    return SOURCE_MODES.get(str(mode).strip().lower(), SOURCE_MODES[SOURCE_MODE_AUTO])


def _filter_by_source(
    candidates: Sequence[bp.BrowserCandidate],
    allowed: Collection[str] | None,
) -> tuple[list[bp.BrowserCandidate], list[bp.BrowserCandidate]]:
    """按来源拆分：`(保留, 被过滤)`；被过滤的重写成 `ok=False + source_not_allowed`。

    只重写**原本通过闸门**的候选：闸门已经判死的候选保留自己的失败原因
    （例如 Firefox 自定义构建的 `not_playwright_build`），这样 UI 上的
    「为什么没有」才说得清到底是哪一层拦的。
    """
    if allowed is None:
        return list(candidates), []
    allowed_set = frozenset(allowed)
    kept: list[bp.BrowserCandidate] = []
    filtered: list[bp.BrowserCandidate] = []
    for candidate in candidates:
        if candidate.source in allowed_set:
            kept.append(candidate)
            continue
        if not candidate.ok:
            kept.append(candidate)  # 已经是失败候选：保持原原因，交给 rejected 展示
            continue
        filtered.append(
            replace(
                candidate,
                ok=False,
                reason=bp.REASON_SOURCE_NOT_ALLOWED,
                detail=(
                    f"来源 {candidate.source} 不在 browserSource 允许的集合内"
                    f"（允许：{', '.join(sorted(allowed_set))}）"
                ),
            )
        )
    return kept, filtered

#: 「为什么没有」明细里单条候选的缩进与模板。
_REJECTED_LINE: str = "  - {source} {channel} {version} {path}：{reason}（{detail}）"


# ---------------------------------------------------------------- 排序键


def source_rank(source: str) -> int:
    """来源优先级（§3.3 第 2 条）；未知来源排在所有已知来源之后。"""
    return bp.SOURCE_RANK.get(source, bp.DEFAULT_SOURCE_RANK)


def channel_rank(channel: str) -> int:
    """通道优先级（§3.3 第 3 条）；未知通道按 `unknown` 处理。"""
    return bp.CHANNEL_RANK.get(channel, bp.DEFAULT_CHANNEL_RANK)


def arch_penalty(candidate: bp.BrowserCandidate, host_arch: str = "") -> int:
    """架构降权位（§3.3 第 4 条）：0 = 与宿主一致（或架构未知），1 = 需要转译。

    `host_arch` 为空时视为「宿主架构未知」，所有候选同分——宁可交给版本号
    决定，也不要凭空的架构判断把真实可用的候选压下去。
    """
    host = bp.normalize_arch(host_arch)
    arch = bp.normalize_arch(candidate.arch or "")
    if not host or not arch:
        return 0
    return 0 if arch == host else 1


def version_key(version: str | None) -> tuple[int, ...]:
    """版本号 → 可比较元组（升序 = 更优先）：语义版本 > revision > 无版本。

    实现细节：语义版本按点号切段后取负并补齐到 `_VERSION_WIDTH` 段，
    这样「段数不同」也能正确比较（`145.0` → `(-145, 0, 0, ...)` 比
    `145.0.1` → `(-145, 0, -1, ...)` 大，即 145.0 更旧）。
    """
    if not version:
        return (_VERSION_RANK_UNKNOWN,)
    text = version.strip()
    if not text:
        return (_VERSION_RANK_UNKNOWN,)

    revision = _REVISION_RE.match(text)
    if revision:
        return (_VERSION_RANK_REVISION, -int(revision.group(1)))

    if _SEMVER_RE.match(text):
        numbers = [int(part) for part in text.split(".")][:_VERSION_WIDTH]
        padded = [-number for number in numbers]
        padded.extend([0] * (_VERSION_WIDTH - len(padded)))
        return (_VERSION_RANK_SEMVER, *padded)

    # 认不出的版本串（例如 "Chrome Dev"）：按无版本处理，绝不因此崩溃。
    return (_VERSION_RANK_UNKNOWN,)


def sort_key(candidate: bp.BrowserCandidate, host_arch: str = "") -> tuple[object, ...]:
    """完整排序键（升序 = 优先）：来源 → 通道 → 架构 → 版本倒序 → 路径。"""
    return (
        source_rank(candidate.source),
        channel_rank(candidate.channel),
        arch_penalty(candidate, host_arch),
        version_key(candidate.version),
        candidate.path,
    )


# ---------------------------------------------------------------- 选择


def rank(
    candidates: Iterable[bp.BrowserCandidate],
    *,
    host_arch: str = "",
    include_rejected: bool = False,
    allowed_sources: Collection[str] | None = None,
) -> tuple[bp.BrowserCandidate, ...]:
    """排序后的候选；默认只保留通过闸门且来源被允许的（规则 1）。

    `allowed_sources` 为 `None` 表示不过滤（`browserSource=auto`，默认行为不变）；
    被过滤掉的候选在 `include_rejected=True` 时以 `source_not_allowed` 原因出现在结果里。
    """
    considered, filtered = _filter_by_source(list(candidates), allowed_sources)
    items = [candidate for candidate in considered if include_rejected or candidate.ok]
    if include_rejected:
        items.extend(filtered)
    return tuple(sorted(items, key=lambda item: sort_key(item, host_arch)))


def select(
    candidates: Iterable[bp.BrowserCandidate],
    *,
    host_arch: str = "",
    allowed_sources: Collection[str] | None = None,
) -> bp.BrowserCandidate | None:
    """选一个；没有通过闸门且来源被允许的候选时返回 `None`（规则 6）。"""
    ranked = rank(candidates, host_arch=host_arch, allowed_sources=allowed_sources)
    return ranked[0] if ranked else None


@dataclass(frozen=True, slots=True)
class EngineSelection:
    """一个引擎的选择结果（`selected` 为 None 时看 `reason` + `explanation`）。"""

    engine: str
    selected: bp.BrowserCandidate | None = None
    ranked: tuple[bp.BrowserCandidate, ...] = ()
    rejected: tuple[bp.BrowserCandidate, ...] = ()
    reason: str = ""
    explanation: str = ""

    @property
    def available(self) -> bool:
        return self.selected is not None


@dataclass(frozen=True, slots=True)
class ProvisionReport:
    """两个引擎的完整选择结果（`status()` / `--browser-status` 的数据源）。"""

    selections: tuple[EngineSelection, ...] = ()
    host_arch: str = ""

    def for_engine(self, engine: str) -> EngineSelection | None:
        for selection in self.selections:
            if selection.engine == engine:
                return selection
        return None

    @property
    def by_engine(self) -> dict[str, EngineSelection]:
        return {selection.engine: selection for selection in self.selections}

    @property
    def ready(self) -> bool:
        """至少一个引擎可用（与 `/healthz` 的 `available` 同语义）。"""
        return any(selection.available for selection in self.selections)


def explain_missing(
    engine: str,
    candidates: Sequence[bp.BrowserCandidate],
) -> str:
    """「为什么没有」明细：没有候选 vs 全部被闸门拦下（逐条带 reason）。"""
    considered = [candidate for candidate in candidates if candidate.engine == engine]
    if not considered:
        return _MISSING_HINTS.get(engine, _DEFAULT_MISSING_HINT)

    passed = [candidate for candidate in considered if candidate.ok]
    if passed:
        return ""

    filtered = any(
        candidate.reason == bp.REASON_SOURCE_NOT_ALLOWED for candidate in considered
    )
    header = (
        f"候选全部不可用（{len(considered)} 条，含 browserSource 过滤）："
        if filtered
        else f"候选全部被闸门拦下（{len(considered)} 条）："
    )
    lines = [header]
    for candidate in sorted(considered, key=lambda item: sort_key(item)):
        lines.append(
            _REJECTED_LINE.format(
                source=candidate.source,
                channel=candidate.channel,
                version=candidate.version or "未知版本",
                path=candidate.path,
                reason=candidate.reason,
                detail=candidate.detail or "无附加信息",
            )
        )
    return "\n".join(lines)


def selection_for(
    engine: str,
    candidates: Sequence[bp.BrowserCandidate],
    *,
    host_arch: str = "",
    allowed_sources: Collection[str] | None = None,
) -> EngineSelection:
    """单引擎选择：来源过滤 → 排序 → 取第一 + 失败明细。

    `allowed_sources=None` 与改动前逐字一致；被来源过滤掉的候选进 `rejected`，
    原因是候选级的 `source_not_allowed`（不是新的错误码）。
    """
    considered = [candidate for candidate in candidates if candidate.engine == engine]
    kept, filtered = _filter_by_source(considered, allowed_sources)
    ranked = tuple(
        sorted(
            (candidate for candidate in kept if candidate.ok),
            key=lambda item: sort_key(item, host_arch),
        )
    )
    rejected = tuple(
        sorted(
            [*(candidate for candidate in kept if not candidate.ok), *filtered],
            key=lambda item: sort_key(item, host_arch),
        )
    )
    if ranked:
        return EngineSelection(
            engine=engine,
            selected=ranked[0],
            ranked=ranked,
            rejected=rejected,
            reason="",
            explanation="",
        )
    reason = bp.SELECTION_NO_CANDIDATE if not considered else bp.SELECTION_ALL_REJECTED
    return EngineSelection(
        engine=engine,
        selected=None,
        ranked=(),
        rejected=rejected,
        reason=reason,
        explanation=explain_missing(engine, [*kept, *filtered]),
    )


def resolve_all(
    candidates: Sequence[bp.BrowserCandidate],
    *,
    host_arch: str = "",
    engines: Sequence[str] = bp.ENGINES,
    allowed_sources: Collection[str] | None = None,
) -> ProvisionReport:
    """按引擎分组选择（`--browser-status` 与 GUI 向导的主入口）。"""
    selections = tuple(
        selection_for(
            engine,
            candidates,
            host_arch=host_arch,
            allowed_sources=allowed_sources,
        )
        for engine in engines
    )
    return ProvisionReport(selections=selections, host_arch=host_arch)
