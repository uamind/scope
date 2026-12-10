#!/usr/bin/env python3
"""生成 UA 对拍夹具：Python build_ua() ←→ Kotlin UaComposer 的唯一真值。

契约（改夹具前先读 android/app/src/test/resources/README.md）：

* 输入 = specs/models/android.jsonl + specs/shells/*.json + specs/versions/*.json。
  机型只取「随包快照」登记过的那些（默认 assets/spec-seed），Kotlin 单测才能离线
  解析 model_id；快照机型记录必须与 specs/models 逐字段一致，否则直接报错。
* 输出 = android/app/src/test/resources/ua-golden.json。同一份输入 + 同一 seed，
  两次运行逐字节相同：没有时间戳、没有绝对路径、没有浮点、固定排序、固定键序。
* 不复制算法：每条向量都真的调用 libs.ua_builder.build_ua() 渲染。会话层随机段
  （REV / MMWEBID / Soul token / Soul time）与壳 variant 选择用固定值经 session 注入，
  因此 build_ua 的随机源不参与比对——对拍的是「文法与字段来源」，不是加权抽样与
  随机数发生器本身。
* data_version 取自快照 manifest：数据换了就必须重跑本脚本，否则夹具自相矛盾。
* 本脚本只读 libs/ua_builder.py，不改它的语义。

用法：

    python3 tools/gen_ua_golden.py                  # 生成 / 覆盖夹具
    python3 tools/gen_ua_golden.py --check          # 只校验夹具是否最新，不一致退出 1（CI 用）
    python3 tools/gen_ua_golden.py --count 20 --out /tmp/ua-golden.json
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import random
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:  # 直接执行脚本时让 libs/ 可导入
    sys.path.insert(0, str(REPO_ROOT))

from libs import spec_registry, ua_builder  # noqa: E402  (先注入 sys.path)
from libs.ua_builder import UABuildError  # noqa: E402

SCHEMA_VERSION = 1
DEFAULT_SEED = 20261130
DEFAULT_COUNT = 200
DEFAULT_OUT = "android/app/src/test/resources/ua-golden.json"
DEFAULT_MANIFEST = "android/app/src/main/assets/spec-seed/manifest.seed.json"
DEFAULT_SPECS_ROOT = "specs"

#: 每个壳的配额权重，总和 200 = 默认向量数。四个壳的配额等于 41 个
#: (机型, 系统变体) 组合数，第一轮就能把组合铺满；QQ 只有 22 个组合可用
#: （缺 Pixel 宽度的机型被 ua_builder 拒绝），配额 36 靠第二轮换版本/网络拉开差异。
SHELL_WEIGHTS: dict[str, int] = {
    "browser.android": 41,
    "webview.android": 41,
    "wechat.android": 41,
    "soul.android": 41,
    "qq.android": 36,
}

#: 网络类型按 ua_builder.NET_TYPE_ALIASES 的输入别名（小写）轮转，渲染成 WIFI/4G/…
NET_TYPES: tuple[str, ...] = ("wifi", "4g", "5g", "3g", "2g")

#: 壳 tokens 里出现的「会话层随机值」来源 → session 键（与 build_ua 的 session 语义一致）。
_SESSION_SOURCES: tuple[tuple[str, str], ...] = (
    ("derived.rev", "rev"),
    ("derived.mmwebid", "mmwebid"),
    ("derived.soul_token", "soul_token"),
    ("derived.soul_time", "soul_time"),
)

_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)*$")


class GoldenError(RuntimeError):
    """夹具不成立：输入漂移、数据自相矛盾或凑不够向量。"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _repo_rel(path: Path) -> str:
    """仓库内相对路径（POSIX）：夹具里不出现绝对路径，换机器也逐字节相同。"""
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError as exc:
        raise GoldenError(f"路径不在仓库内，无法写进夹具：{path}") from exc


def _display_path(path: Path) -> str:
    """打印用路径：仓库内给相对路径，仓库外（如 --out /tmp/x.json）给绝对路径。"""
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path)


def _resolve(arg_path: str, *, base: Path = REPO_ROOT) -> Path:
    """命令行路径：绝对路径照用，相对路径按仓库根解析（不是 cwd，避免跑法不同结果不同）。"""
    candidate = Path(arg_path).expanduser()
    return candidate if candidate.is_absolute() else (base / candidate)


def _version_key(value: Any) -> tuple[int, ...] | None:
    if not isinstance(value, str) or not _VERSION_RE.fullmatch(value.strip()):
        return None
    return tuple(int(part) for part in value.strip().split("."))


def _compare_versions(left: tuple[int, ...], right: tuple[int, ...]) -> int:
    """与 ua_builder 的 when.min_os/max_os 比较口径一致：缺位补 0 再比。"""
    width = max(len(left), len(right))
    padded_left = left + (0,) * (width - len(left))
    padded_right = right + (0,) * (width - len(right))
    return (padded_left > padded_right) - (padded_left < padded_right)


def _os_in_range(os_version: Any, entry: Mapping[str, Any]) -> bool:
    """系统版本是否落在版本池条目的 [min_os, max_os] 观测区间内。"""
    current = _version_key(os_version)
    if current is None:
        return False
    for field, direction in (("min_os", -1), ("max_os", 1)):
        bound_text = entry.get(field)
        if bound_text is None:
            continue
        bound = _version_key(bound_text)
        if bound is None:
            raise GoldenError(
                f"版本池条目 {entry.get('ver')!r} 的 {field}={bound_text!r} 不是版本号"
            )
        if _compare_versions(current, bound) == direction:
            return False
    return True


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# ---------------------------------------------------------------------------
# 输入：随包快照 + 规范源
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SnapshotInfo:
    """随包快照的登记信息（Kotlin 单测读的就是它）。"""

    data_version: str
    manifest_rel: str
    manifest_sha256: str
    models: tuple[Mapping[str, Any], ...]


def _load_snapshot(manifest_path: Path, specs_root: Path) -> SnapshotInfo:
    """读快照 manifest：取 data_version 与 Android 机型，并校验与 specs/ 不漂移。"""
    try:
        raw = manifest_path.read_bytes()
    except OSError as exc:
        raise GoldenError(f"读不到快照 manifest：{manifest_path}（{exc}）") from exc
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GoldenError(f"快照 manifest 不是合法 JSON：{manifest_path}（{exc}）") from exc
    if not isinstance(manifest, Mapping):
        raise GoldenError(f"快照 manifest 必须是 JSON 对象：{manifest_path}")

    data_version = manifest.get("data_version")
    if not isinstance(data_version, str) or not data_version.strip():
        raise GoldenError(f"{_repo_rel(manifest_path)} 缺 data_version")
    data_version = data_version.strip()

    snapshot_root = manifest_path.parent
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise GoldenError(f"{_repo_rel(manifest_path)} 没有 files 列表")

    models: list[Mapping[str, Any]] = []
    for entry in files:
        if not isinstance(entry, Mapping):
            raise GoldenError(f"{_repo_rel(manifest_path)} 的 files[] 必须是对象")
        rel = entry.get("path")
        kind = entry.get("kind")
        if not isinstance(rel, str) or not rel:
            raise GoldenError(f"{_repo_rel(manifest_path)} 的 files[].path 缺失")
        shipped = snapshot_root / rel
        if kind == "models":
            if entry.get("platform") != "android":
                continue  # Android 端不做 iOS 版本，只取 android 机型
            try:
                data = shipped.read_bytes()
            except OSError as exc:
                raise GoldenError(f"快照缺机型文件：{shipped}（{exc}）") from exc
            expected = entry.get("sha256")
            if isinstance(expected, str) and expected and _sha256(data) != expected:
                raise GoldenError(f"快照机型文件 sha256 与 manifest 不符：{shipped}")
            try:
                records = [
                    json.loads(line)
                    for line in data.decode("utf-8").splitlines()
                    if line.strip()
                ]
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise GoldenError(f"快照机型 JSONL 解析失败：{shipped}（{exc}）") from exc
            declared = entry.get("records")
            if isinstance(declared, int) and declared != len(records):
                raise GoldenError(
                    f"快照机型条数与 manifest 不符：{shipped}"
                    f"（manifest {declared} / 实读 {len(records)}）"
                )
            models.extend(record for record in records if isinstance(record, Mapping))
        elif kind in ("shells", "versions"):
            # 壳/版本池必须是 specs/ 的原样拷贝：夹具按 specs 生成，Kotlin 端按快照解析。
            source = specs_root / rel
            if not source.is_file():
                raise GoldenError(f"specs 缺少 {source}")
            if not shipped.is_file() or shipped.read_bytes() != source.read_bytes():
                raise GoldenError(
                    f"随包快照与 specs 不一致：{rel}；先重建种子包"
                    "（python3 tools/build_spec_pack.py --skip-remote"
                    " --seed-out android/app/src/main/assets/spec-seed）"
                )

    if not models:
        raise GoldenError(f"{_repo_rel(manifest_path)} 没有登记 Android 机型")
    counts = manifest.get("counts")
    if isinstance(counts, Mapping):
        declared_models = counts.get("models_android")
        if isinstance(declared_models, int) and declared_models != len(models):
            raise GoldenError(
                f"快照 manifest counts.models_android={declared_models}"
                f" 与实际 {len(models)} 条机型不符"
            )
    return SnapshotInfo(
        data_version=data_version,
        manifest_rel=_repo_rel(manifest_path),
        manifest_sha256=_sha256(raw),
        models=tuple(models),
    )


def _load_specs_models(specs_root: Path) -> dict[str, Mapping[str, Any]]:
    path = specs_root / "models" / "android.jsonl"
    if not path.is_file():
        raise GoldenError(f"缺少机型规范：{path}")
    records = spec_registry.read_jsonl(path)
    models: dict[str, Mapping[str, Any]] = {}
    for record in records:
        if not isinstance(record, Mapping):
            raise GoldenError(f"{path} 里有一行不是 JSON 对象")
        model_id = record.get("id")
        if not isinstance(model_id, str) or not model_id:
            raise GoldenError(f"{path} 里有一条机型缺 id")
        if model_id in models:
            raise GoldenError(f"{path} 里机型 id 重复：{model_id}")
        models[model_id] = record
    return models


def _resolve_models(
    snapshot: SnapshotInfo, specs_models: Mapping[str, Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """按快照登记顺序取 specs 的机型记录，并逐字段比对（数据换了就报错）。"""
    resolved: list[Mapping[str, Any]] = []
    for record in snapshot.models:
        model_id = record.get("id")
        if not isinstance(model_id, str) or not model_id:
            raise GoldenError("快照里有一条机型缺 id")
        if record.get("platform") != "android":
            raise GoldenError(f"快照机型 {model_id} 不是 android 平台")
        spec = specs_models.get(model_id)
        if spec is None:
            raise GoldenError(f"快照机型 {model_id} 不在 specs/models/android.jsonl 里")
        if _canonical(record) != _canonical(spec):
            raise GoldenError(
                f"快照机型 {model_id} 与 specs/models 不一致：先重建种子包再生成夹具"
            )
        resolved.append(spec)
    if len({str(model["id"]) for model in resolved}) != len(resolved):
        raise GoldenError("快照机型 id 有重复")
    return resolved


def _load_shells(specs_root: Path) -> dict[str, Mapping[str, Any]]:
    """加载 specs/shells/*.json，只留 Android 壳；壳集合必须与 SHELL_WEIGHTS 一一对应。"""
    documents = spec_registry.load_shells(specs_root)
    if not documents:
        raise GoldenError(f"{specs_root / 'shells'} 下没有壳规范")
    shells: dict[str, Mapping[str, Any]] = {}
    for name in sorted(documents):
        for shell in ua_builder.iter_shells(documents[name]):
            if shell.get("platform") != "android":
                continue  # Android 端不做 iOS 版本（计划书 §1）
            shell_id = shell.get("id")
            if not isinstance(shell_id, str) or not shell_id:
                raise GoldenError(f"shells/{name}.json 里有壳缺 id")
            if shell_id in shells:
                raise GoldenError(f"壳 id 重复：{shell_id}")
            shells[shell_id] = shell
    missing = sorted(set(SHELL_WEIGHTS) - set(shells))
    extra = sorted(set(shells) - set(SHELL_WEIGHTS))
    if missing or extra:
        raise GoldenError(
            f"Android 壳集合变了（缺 {missing or '-'} / 多 {extra or '-'}）："
            "壳文法更新必须连带更新 SHELL_WEIGHTS 与夹具"
        )
    return shells


def _load_pools(
    specs_root: Path, apps: Iterable[str]
) -> dict[str, list[Mapping[str, Any]]]:
    """加载 specs/versions/<app>.json 的 android.pool，并校验 ver 唯一（就是 version_key）。"""
    documents = spec_registry.load_versions(specs_root)
    pools: dict[str, list[Mapping[str, Any]]] = {}
    for app in sorted(set(apps)):
        document = documents.get(app)
        if not isinstance(document, Mapping):
            raise GoldenError(f"缺少版本池 specs/versions/{app}.json")
        platform_node = document.get("android")
        if not isinstance(platform_node, Mapping):
            raise GoldenError(f"specs/versions/{app}.json 没有 android 段")
        pool = platform_node.get("pool")
        if not isinstance(pool, list) or not pool:
            raise GoldenError(f"specs/versions/{app}.json 的 android.pool 为空")
        entries: list[Mapping[str, Any]] = []
        seen: set[str] = set()
        for entry in pool:
            if not isinstance(entry, Mapping):
                raise GoldenError(f"specs/versions/{app}.json 的 pool[] 必须是对象")
            ver = entry.get("ver")
            if not isinstance(ver, str) or not ver.strip():
                raise GoldenError(f"specs/versions/{app}.json 有版本条目缺 ver")
            ver = ver.strip()
            if ver in seen:
                raise GoldenError(f"specs/versions/{app}.json 的 ver 不唯一：{ver}")
            seen.add(ver)
            entries.append(entry)
        pools[app] = entries
    return pools


# ---------------------------------------------------------------------------
# 配额与壳内取样
# ---------------------------------------------------------------------------


def _allocate(weights: Mapping[str, int], total: int) -> dict[str, int]:
    """最大余数法分配配额；total=200 时正好还原 SHELL_WEIGHTS 的 41/41/41/41/36。"""
    if total <= 0:
        raise GoldenError("向量条数必须为正")
    keys = sorted(weights)
    if not keys or sum(weights[key] for key in keys) <= 0:
        raise GoldenError("配额权重要求和为正")
    weight_sum = sum(weights[key] for key in keys)
    base = {key: total * weights[key] // weight_sum for key in keys}
    remainders = sorted(
        keys, key=lambda key: (-(total * weights[key] % weight_sum), key)
    )
    leftover = total - sum(base.values())
    for key in remainders[:leftover]:
        base[key] += 1
    return base


def _next_entry(
    entries: Sequence[Mapping[str, Any]], cursor: int, os_version: Any
) -> tuple[Mapping[str, Any] | None, int]:
    """轮转取下一个落在系统版本区间内的版本池条目（保证版本覆盖，只用观测过的组合）。"""
    total = len(entries)
    for offset in range(total):
        index = (cursor + offset) % total
        entry = entries[index]
        if _os_in_range(os_version, entry):
            return entry, (index + 1) % total
    return None, cursor


def _session_keys(shell: Mapping[str, Any]) -> tuple[str, ...]:
    """壳模板实际用到的会话层随机值（固定顺序）——只钉这些，不塞无关字段。"""
    sources: set[str] = set()
    tokens = shell.get("tokens")
    if isinstance(tokens, Mapping):
        for spec in tokens.values():
            if isinstance(spec, Mapping):
                source = spec.get("source")
                if isinstance(source, str):
                    sources.add(source)
    return tuple(name for source, name in _SESSION_SOURCES if source in sources)


def _session_values(
    model: Mapping[str, Any], keys: Sequence[str], nonce: str
) -> dict[str, str]:
    """用夹具种子合成会话层随机值；形状与 ua_builder 的默认生成器一致，可回放。"""
    rng = random.Random(f"{nonce}|session")
    values: dict[str, str] = {}
    for key in keys:
        if key == "rev":
            values["rev"] = rng.randbytes(20).hex()
        elif key == "mmwebid":
            values["mmwebid"] = str(rng.randrange(10**11, 10**12))
        elif key == "soul_token":
            identity = model.get("identity")
            raw_model = identity.get("model") if isinstance(identity, Mapping) else None
            if not isinstance(raw_model, str) or not raw_model.strip():
                raise GoldenError(
                    f"{model.get('id')}: 壳需要 soul_token，但 identity.model 为空"
                )
            payload = raw_model.strip().encode("utf-8")
            size = max(16, len(payload))
            payload += rng.randbytes(size - len(payload))
            prefix = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
            values["soul_token"] = f"{prefix}__{rng.randbytes(16).hex()}"
        elif key == "soul_time":
            values["soul_time"] = (
                f"{rng.randint(1, 12):02d}{rng.randint(1, 28):02d}"
                f"{rng.randint(0, 23):02d}{rng.randint(0, 59):02d}"
            )
        else:  # pragma: no cover - 只有新增 _SESSION_SOURCES 才会走到
            raise GoldenError(f"未知的会话层随机键：{key}")
    return values


class _VariantProbe(random.Random):
    """记录 build_ua 加权选中的壳 variant id：选择用真实权重，不重写抽样算法。"""

    last_choice_id: str | None = None

    def choices(
        self,
        population: Sequence[Any],
        weights: Sequence[float] | None = None,
        *,
        cum_weights: Sequence[float] | None = None,
        k: int = 1,
    ) -> list[Any]:
        picked = super().choices(
            population, weights=weights, cum_weights=cum_weights, k=k
        )
        if picked:
            first = picked[0]
            chosen = first.get("id") if isinstance(first, Mapping) else None
            self.last_choice_id = str(chosen) if chosen is not None else None
        return picked


def _build_vector(
    model: Mapping[str, Any],
    variant_index: int,
    shell: Mapping[str, Any],
    entry: Mapping[str, Any],
    net_type: str,
    *,
    seed: int,
    nonce: str,
    data_version: str,
) -> dict[str, Any] | None:
    """渲染一条向量；ua_builder 拒绝的组合返回 None（缺数据就跳过，不兜底）。"""
    probe = _VariantProbe(f"{seed}|probe|{nonce}")
    try:
        ua_builder.build_ua(model, variant_index, shell, entry, net_type, probe)
    except UABuildError:
        return None

    session: dict[str, str] = {}
    if shell.get("variants"):
        if probe.last_choice_id is None:  # pragma: no cover - 有 variants 必然选中
            raise GoldenError(
                f"壳 {shell.get('id')} 有 variants 却没有选中任何一条：{nonce}"
            )
        session["variant_id"] = probe.last_choice_id
    for key, value in _session_values(
        model, _session_keys(shell), f"{seed}|{nonce}"
    ).items():
        session[key] = value

    ua = ua_builder.build_ua(
        model,
        variant_index,
        shell,
        entry,
        net_type,
        random.Random(f"{seed}|render-a|{nonce}"),
        session=session,
    )
    alternate = ua_builder.build_ua(
        model,
        variant_index,
        shell,
        entry,
        net_type,
        random.Random(f"{seed}|render-b|{nonce}"),
        session=session,
    )
    if ua != alternate:
        raise GoldenError(
            f"会话层没钉住随机段：{nonce}；检查 ua_builder 是否新增了派生随机值"
        )
    if not ua or ua != ua.strip() or "\n" in ua:
        raise GoldenError(f"UA 渲染异常（空串或含换行）：{nonce}")

    return {
        "model_id": str(model["id"]),
        "variant_index": variant_index,
        "shell_id": str(shell["id"]),
        "version_key": str(entry["ver"]),
        "net_type": net_type,
        "session": session,
        "ua": ua,
        "data_version": data_version,
    }


def _generate_shell(
    shell: Mapping[str, Any],
    models: Sequence[Mapping[str, Any]],
    pool: Sequence[Mapping[str, Any]],
    quota: int,
    *,
    seed: int,
    net_types: Sequence[str],
    data_version: str,
) -> list[dict[str, Any]]:
    """为一个壳凑够 quota 条向量：机型/变体轮转 + 版本池轮转 + 网络轮转。"""
    shell_id = str(shell["id"])
    combos: list[tuple[Mapping[str, Any], int]] = []
    for model in models:
        variants = model.get("os", {}).get("variants") or []
        for variant_index in range(len(variants)):
            combos.append((model, variant_index))
    if not combos:
        raise GoldenError(f"{shell_id}: 没有可用的 (机型, 系统变体)")

    plan = random.Random(f"{seed}|plan|{shell_id}")
    plan.shuffle(combos)
    entries = list(pool)
    plan.shuffle(entries)
    nets = list(net_types)
    plan.shuffle(nets)

    vectors: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str, str]] = set()
    attempts = 0
    budget = quota * 80 + 400
    cursor = 0
    net_cursor = 0
    rounds = 0

    while len(vectors) < quota and attempts < budget:
        if rounds:
            plan.shuffle(combos)  # 第二轮起换顺序，避免同一批组合先撞满
        rounds += 1
        for model, variant_index in combos:
            if len(vectors) >= quota or attempts >= budget:
                break
            variants = model.get("os", {}).get("variants") or []
            variant = variants[variant_index] if variant_index < len(variants) else {}
            os_version = (
                variant.get("version") if isinstance(variant, Mapping) else None
            )
            entry, cursor = _next_entry(entries, cursor, os_version)
            if entry is None:
                continue
            net_type = nets[net_cursor % len(nets)]
            net_cursor += 1
            attempts += 1
            key = (str(model["id"]), variant_index, str(entry["ver"]), net_type)
            if key in seen:
                continue
            vector = _build_vector(
                model,
                variant_index,
                shell,
                entry,
                net_type,
                seed=seed,
                nonce="|".join(str(part) for part in key),
                data_version=data_version,
            )
            if vector is None:
                continue
            seen.add(key)
            vectors.append(vector)

    if len(vectors) < quota:
        raise GoldenError(
            f"{shell_id}: 只凑到 {len(vectors)}/{quota} 条"
            f"（尝试 {attempts} 次 / 预算 {budget}）"
        )
    return vectors


# ---------------------------------------------------------------------------
# 文档装配
# ---------------------------------------------------------------------------


def _sources(specs_root: Path, apps: Iterable[str]) -> dict[str, str]:
    """输入文件清单 + sha256：数据换了一眼能看出来。"""
    paths = [specs_root / "models" / "android.jsonl"]
    for app in sorted(set(apps)):
        paths.append(specs_root / "shells" / f"{app}.json")
        paths.append(specs_root / "versions" / f"{app}.json")
    sources: dict[str, str] = {}
    for path in paths:
        if not path.is_file():
            raise GoldenError(f"缺少输入文件：{path}")
        sources[_repo_rel(path)] = _sha256(path.read_bytes())
    return sources


def _coverage(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    coverage: dict[str, dict[str, int]] = {}
    for shell_id in sorted(SHELL_WEIGHTS):
        shell_rows = [row for row in rows if row["shell_id"] == shell_id]
        coverage[shell_id] = {
            "vectors": len(shell_rows),
            "models": len({str(row["model_id"]) for row in shell_rows}),
            "variants": len(
                {
                    (str(row["model_id"]), int(row["variant_index"]))
                    for row in shell_rows
                }
            ),
            "versions": len({str(row["version_key"]) for row in shell_rows}),
            "net_types": len({str(row["net_type"]) for row in shell_rows}),
        }
    return coverage


#: 覆盖下限：低于这些值说明取样退化或输入数据缩水，夹具必须重审。
#: 数值按当前实测留余量（实测见 android/app/src/test/resources/README.md 的覆盖表）。
MIN_COVERAGE: dict[str, dict[str, int]] = {
    # 实测（seed=20261130、200 条）：browser 24/40/12/5、webview 24/40/17/5、
    # wechat 24/40/4/5、soul 24/40/24/5、qq 11/22/18/5；这里各留一档余量。
    "browser.android": {"models": 20, "variants": 35, "versions": 10, "net_types": 5},
    "webview.android": {"models": 20, "variants": 35, "versions": 14, "net_types": 5},
    "wechat.android": {"models": 20, "variants": 35, "versions": 4, "net_types": 5},
    "soul.android": {"models": 20, "variants": 35, "versions": 20, "net_types": 5},
    "qq.android": {"models": 8, "variants": 18, "versions": 14, "net_types": 5},
}


def _validate_rows(
    rows: Sequence[Mapping[str, Any]], count: int, quotas: Mapping[str, int]
) -> None:
    """结构/唯一性必查；覆盖下限只在默认 200 条（=上线夹具）时强查。

    --count 小于 200 是小样本自检（单条壳只有几条向量），此时按 41 条的量级定的
    下限没有意义，改为只查「每个壳的条数等于配额」。
    """
    if len(rows) != count:
        raise GoldenError(f"向量条数 {len(rows)} != 计划 {count}")
    keys = {
        (
            str(row["shell_id"]),
            str(row["model_id"]),
            int(row["variant_index"]),
            str(row["version_key"]),
            str(row["net_type"]),
        )
        for row in rows
    }
    if len(keys) != len(rows):
        raise GoldenError("存在完全重复的 (壳, 机型, 变体, 版本, 网络) 向量")
    coverage = _coverage(rows)
    for shell_id, quota in sorted(quotas.items()):
        if coverage[shell_id]["vectors"] != quota:
            raise GoldenError(
                f"{shell_id} 的向量数 {coverage[shell_id]['vectors']} != 配额 {quota}"
            )
    if count < DEFAULT_COUNT:
        return  # 小样本自检：覆盖下限按 200 条口径定的，这里不适用
    for shell_id, floor in sorted(MIN_COVERAGE.items()):
        actual = coverage[shell_id]
        for field, minimum in floor.items():
            if actual[field] < minimum:
                raise GoldenError(
                    f"{shell_id} 的 {field} 覆盖 {actual[field]} 低于下限 {minimum}："
                    "取样退化或输入数据缩水，先查明再更新夹具"
                )


def build_document(
    *,
    seed: int = DEFAULT_SEED,
    count: int = DEFAULT_COUNT,
    manifest_path: Path | None = None,
    specs_root: Path | None = None,
) -> tuple[dict[str, Any], bytes]:
    """装配整个夹具文档；返回 (document, UTF-8 字节)。纯函数：同输入同输出。"""
    manifest_path = manifest_path or _resolve(DEFAULT_MANIFEST)
    specs_root = specs_root or _resolve(DEFAULT_SPECS_ROOT)
    if not specs_root.is_dir():
        raise GoldenError(f"specs 根目录不存在：{specs_root}")

    snapshot = _load_snapshot(manifest_path, specs_root)
    models = _resolve_models(snapshot, _load_specs_models(specs_root))
    shells = _load_shells(specs_root)
    pools = _load_pools(specs_root, (str(shell["app"]) for shell in shells.values()))
    quotas = _allocate(SHELL_WEIGHTS, count)

    rows: list[dict[str, Any]] = []
    for shell_id in sorted(SHELL_WEIGHTS):
        shell = shells[shell_id]
        rows.extend(
            _generate_shell(
                shell,
                models,
                pools[str(shell["app"])],
                quotas[shell_id],
                seed=seed,
                net_types=NET_TYPES,
                data_version=snapshot.data_version,
            )
        )

    rows.sort(
        key=lambda row: (
            str(row["shell_id"]),
            str(row["model_id"]),
            int(row["variant_index"]),
            str(row["version_key"]),
            str(row["net_type"]),
        )
    )
    vectors: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        vector: dict[str, Any] = {"index": index}
        vector.update(row)
        vectors.append(vector)
    _validate_rows(vectors, count, quotas)

    document: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generator": "tools/gen_ua_golden.py",
        "seed": seed,
        "count": len(vectors),
        "data_version": snapshot.data_version,
        "snapshot": {
            "manifest": snapshot.manifest_rel,
            "sha256": snapshot.manifest_sha256,
        },
        "net_types": list(NET_TYPES),
        "shell_quotas": {shell_id: quotas[shell_id] for shell_id in sorted(quotas)},
        "coverage": _coverage(vectors),
        "sources": _sources(
            specs_root, (str(shell["app"]) for shell in shells.values())
        ),
        "vectors": vectors,
    }
    payload = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    return document, payload.encode("utf-8")


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------


def _summary(document: Mapping[str, Any], payload: bytes) -> str:
    lines = [
        f"UA golden 夹具：{document['count']} 条 · data_version={document['data_version']}"
        f" · seed={document['seed']}"
    ]
    coverage = document["coverage"]
    for shell_id in sorted(coverage):
        item = coverage[shell_id]
        lines.append(
            f"  {shell_id:<17} {item['vectors']:>3} 条"
            f" · 机型 {item['models']:>2} · 变体 {item['variants']:>2}"
            f" · 版本 {item['versions']:>2} · 网络 {item['net_types']}"
        )
    lines.append(f"字节数 {len(payload)} · sha256 {_sha256(payload)}")
    return "\n".join(lines)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="生成 / 校验 Android UA 对拍夹具（ua-golden.json）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python3 tools/gen_ua_golden.py\n"
            "  python3 tools/gen_ua_golden.py --check\n"
        ),
    )
    parser.add_argument(
        "--out", default=DEFAULT_OUT, help="输出路径（相对仓库根），默认 %(default)s"
    )
    parser.add_argument(
        "--manifest",
        default=DEFAULT_MANIFEST,
        help="随包快照 manifest（相对仓库根），提供 data_version 与机型白名单，默认 %(default)s",
    )
    parser.add_argument(
        "--specs-root", default=DEFAULT_SPECS_ROOT, help="规格根目录，默认 %(default)s"
    )
    parser.add_argument(
        "--seed", type=int, default=DEFAULT_SEED, help="固定随机种子，默认 %(default)s"
    )
    parser.add_argument(
        "--count", type=int, default=DEFAULT_COUNT, help="向量条数，默认 %(default)s"
    )
    parser.add_argument(
        "--check", action="store_true", help="只校验磁盘上的夹具是否与重算结果逐字节一致"
    )
    parser.add_argument(
        "--no-stability-check",
        action="store_true",
        help="跳过「同一输入连算两遍必须逐字节相同」的自检（默认开启）",
    )
    parser.add_argument("--quiet", action="store_true", help="不打印覆盖摘要")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    out_path = _resolve(args.out)
    manifest_path = _resolve(args.manifest)
    specs_root = _resolve(args.specs_root)
    try:
        document, payload = build_document(
            seed=args.seed,
            count=args.count,
            manifest_path=manifest_path,
            specs_root=specs_root,
        )
        if not args.no_stability_check:
            _, again = build_document(
                seed=args.seed,
                count=args.count,
                manifest_path=manifest_path,
                specs_root=specs_root,
            )
            if again != payload:
                raise GoldenError("同一输入连算两遍结果不一致：夹具不可复现")
    except GoldenError as exc:
        print(f"ERROR  {exc}", file=sys.stderr)
        return 1

    if args.check:
        if not out_path.is_file():
            print(f"ERROR  夹具不存在：{out_path}", file=sys.stderr)
            return 1
        existing = out_path.read_bytes()
        if existing == payload:
            if not args.quiet:
                print(_summary(document, payload))
                print(f"OK  {_display_path(out_path)} 与重算结果逐字节一致")
            return 0
        if not args.quiet:
            print(
                f"FAIL  夹具已过期：{_display_path(out_path)}"
                f"（磁盘 {len(existing)} 字节 / 重算 {len(payload)} 字节）"
            )
            print("      数据或规格变了就必须重跑本脚本，并在 PR 里显式更新夹具。")
        return 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(payload)
    if not args.quiet:
        print(_summary(document, payload))
        print(f"写入 {_display_path(out_path)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
