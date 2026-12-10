#!/usr/bin/env python3
"""Chrome 与 Android 的双向兼容矩阵采集器（min_sdk_matrix.json 的 S3 交付）。

背景：现行 min_sdk_matrix 只有「Chrome 下限」，拦不住「旧 Android 配新 Chrome」
这类真实缺陷（库内 Android ≤10 配 Chrome ≥130 有 42 行）。本脚本把表升级成
双向区间，并且**两个方向都给出处**：

    "10": {"chrome_min": 92, "chrome_max": null}

* chrome_min：该 Android 版本上「最低可能出现的 Chrome 主版本」。
  来源 = Google 官方两套发布数据交叉：Android 平台发布记录（developer.android.com
  的 SDK Revision 1 年月）× Chrome for Android 稳定版发布表（chromiumdash）。
  取「平台 SDK 发布月起第一个 Chrome 稳定版」。用 SDK Revision 1 而不是消费者开卖
  日，是为了让界更宽、少误杀合法组合。
* chrome_max：该 Android 版本「最后一个仍被官方文档列为支持的 Chrome 主版本」。
  来源 = Google Chrome 系统需求页的 Wayback 快照时间线：一旦某次快照把最低
  Android 要求抬高到超过该版本，就取「那次快照日期时的最新 Chrome 主版本」作为上界
  （上界偏宽，宁可少拦也不误杀）；仍被当前文档支持的版本写 null。
* 拿不到出处的一律 null / 省略，不猜（计划书 §6.1「缺数据就是 null」）。
  空值只会让判定「不拦」，不会产生假阳性。

证据：每条 (Android 版本, 方向) 落一行 specs/evidence/spec_db/<date>.jsonl，带
source / ref（URL 或文档标识）/ sha256 / fetched_at，另落三条来源清单行。

用法：

    uv run python scripts/collect_chrome_matrix.py --dry-run
    uv run python scripts/collect_chrome_matrix.py \
        --out specs/os/min_sdk_matrix.json \
        --evidence specs/evidence/spec_db/$(date +%Y%m%d).jsonl

退出码：0 = 成功（含「某些版本没有出处所以写 null」）；2 = 参数/网络彻底失败；
1 = 写盘失败。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.spec_registry import default_specs_root, read_jsonl
from scripts.collect_device_specs import (
    EVIDENCE_SCHEMA,
    CacheStore,
    HttpClient,
    append_jsonl,
    now_iso,
    sha256_bytes,
)

#: chromiumdash 的官方发布表（Chrome for Android 稳定版）；按里程碑逐条查，避免分页漏版本。
CHROMEDASH_URL = (
    "https://chromiumdash.appspot.com/fetch_releases"
    "?channel=Stable&platform=Android&milestone={milestone}&num=200"
)

#: Android 平台发布记录：每个 Android 版本对应一个 h2，第一个 h4 是 SDK Revision 1。
ANDROID_PLATFORMS_URL = "https://developer.android.com/tools/releases/platforms"

#: Chrome 系统需求页（官方）：Wayback 快照给出历年的「Android X or later」。
CHROME_REQUIREMENTS_URL = "https://support.google.com/chrome/a/answer/7100626"
WAYBACK_CDX_URL = (
    "http://web.archive.org/cdx/search/cdx"
    "?url=support.google.com/chrome/a/answer/7100626"
    "&output=json&filter=statuscode:200&collapse=timestamp:6&from=2013&to={year}"
)
WAYBACK_SNAPSHOT_URL = "http://web.archive.org/web/{ts}id_/" + CHROME_REQUIREMENTS_URL

#: 许可证/出处说明（写进证据行，报告里也照抄）。
CHROMEDASH_LICENSE = "Google 官方发布数据（chromiumdash，引用）"
ANDROID_PLATFORMS_LICENSE = "Android Developers 官方文档（引用）"
CHROME_REQUIREMENTS_LICENSE = "Google 官方支持文档（Wayback 快照，引用）"

#: 证据行里用的字段名（按版本拼后缀）。
FIELD_PREFIX = "os.min_sdk_matrix"

#: 双向区间只覆盖 Android 8 以上：更老的版本库里没有样本，采集也没意义。
MIN_ANDROID_VERSION = 8


@dataclass
class ChromeRelease:
    """一个 Chrome 主版本的首次稳定发布时间。"""

    milestone: int
    version: str
    released_at: str  # YYYY-MM-DD
    ref: str
    sha256: str


@dataclass
class AndroidRelease:
    """一个 Android 版本的平台发布记录（SDK Revision 1 的年月）。"""

    version: str
    api_level: int | None
    released_month: str  # YYYY-MM
    ref: str
    sha256: str


@dataclass
class RequirementSnapshot:
    """Chrome 系统需求页的一次快照：当时官方要求的最低 Android 版本。"""

    timestamp: str
    date: str  # YYYY-MM-DD
    android_min: str | None
    ref: str
    sha256: str


@dataclass
class MatrixDerivation:
    """一个 Android 版本的双向区间推导结果（含出处与理由）。"""

    version: str
    chrome_min: int | None = None
    chrome_min_ref: str | None = None
    chrome_min_sha: str | None = None
    chrome_min_detail: str | None = None
    chrome_max: int | None = None
    chrome_max_ref: str | None = None
    chrome_max_sha: str | None = None
    chrome_max_detail: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def _text(payload: str) -> str:
    payload = re.sub(
        r"<script\b.*?</script>", " ", payload, flags=re.DOTALL | re.IGNORECASE
    )
    payload = re.sub(
        r"<style\b.*?</style>", " ", payload, flags=re.DOTALL | re.IGNORECASE
    )
    payload = re.sub(r"<[^>]+>", " ", payload)
    return re.sub(r"\s+", " ", payload).strip()


def fetch_chrome_releases(
    client: HttpClient, *, first: int, last: int
) -> dict[int, ChromeRelease]:
    """逐里程碑取「首个稳定版」的发布时间；取不到的里程碑直接缺席（不补）。"""
    releases: dict[int, ChromeRelease] = {}
    for milestone in range(first, last + 1):
        url = CHROMEDASH_URL.format(milestone=milestone)
        fetched = client.fetch(url, source="chromiumdash")
        if not fetched.ok or fetched.body is None:
            continue
        try:
            items = json.loads(fetched.text)
        except ValueError:
            continue
        entries = [
            item
            for item in items
            if int(item.get("milestone") or 0) == milestone
            and str(item.get("channel")) == "Stable"
        ]
        if not entries:
            continue
        entries.sort(key=lambda item: int(item.get("time") or 0))
        first_entry = entries[0]
        stamp = int(first_entry.get("time") or 0) / 1000.0
        releases[milestone] = ChromeRelease(
            milestone=milestone,
            version=str(first_entry.get("version") or ""),
            released_at=datetime.fromtimestamp(stamp, UTC).strftime("%Y-%m-%d"),
            ref=url,
            sha256=fetched.sha256 or "",
        )
    return releases


def parse_android_platforms(html: str, *, sha: str) -> dict[str, AndroidRelease]:
    """解析 Android 平台发布页：h2 给版本与 API level，其下第一个 h4 给 Revision 1 年月。"""
    releases: dict[str, AndroidRelease] = {}
    # Android 12 起标题写成 "API levels 31, 32"，故 API level 后面允许复数与逗号。
    heading = re.compile(
        r'<h2[^>]*data-text="Android ([0-9.]+) \(API levels? ([0-9, ]+)\)"',
        re.IGNORECASE,
    )
    # h4 形如 data-text="Revision 1 (March 2025)"（有的年份写作 Revision 1 — March 2025）。
    revision = re.compile(
        r'data-text="Revision \d+[^"]*?(\w+) (\d{4})[^"]*"', re.IGNORECASE
    )
    matches = list(heading.finditer(html))
    for index, match in enumerate(matches):
        version = match.group(1)
        api_level = int(re.split(r"[, ]+", match.group(2).strip())[0])
        window_end = (
            matches[index + 1].start() if index + 1 < len(matches) else len(html)
        )
        window = html[match.end() : window_end]
        rev = revision.search(window)
        if rev is None:
            continue
        month_name, year = rev.group(1), rev.group(2)
        try:
            month = datetime.strptime(month_name[:3], "%b").month
        except ValueError:
            continue
        releases[version] = AndroidRelease(
            version=version,
            api_level=api_level,
            released_month=f"{year}-{month:02d}",
            ref=f"{ANDROID_PLATFORMS_URL}#{version}",
            sha256=sha,
        )
    return releases


def fetch_requirement_timeline(client: HttpClient) -> list[RequirementSnapshot]:
    """Chrome 系统需求页的历史快照：每次快照当时官方要求的最低 Android。"""
    cdx_url = WAYBACK_CDX_URL.format(year=datetime.now().year)
    index = client.fetch(cdx_url, source="chrome_requirements_wayback")
    if not index.ok or index.body is None:
        return []
    try:
        rows = json.loads(index.text)[1:]
    except (ValueError, IndexError):
        return []
    snapshots: list[RequirementSnapshot] = []
    # 官方页两种写法："Android 10 or later" 与 "Android 8.0 Oreo"（同句锚点是 you'll need:）。
    pattern = re.compile(
        r"on Android,\s*you'?ll need:\s*Android\s+(\d+(?:\.\d+)?)",
        re.IGNORECASE,
    )
    fallback = re.compile(r"Android\s+(\d+(?:\.\d+)?)\s*(?:or later|\+)")
    for row in rows:
        timestamp = str(row[1])
        url = WAYBACK_SNAPSHOT_URL.format(ts=timestamp)
        fetched = client.fetch(url, source="chrome_requirements_wayback")
        if not fetched.ok or fetched.body is None:
            snapshots.append(
                RequirementSnapshot(
                    timestamp=timestamp,
                    date=f"{timestamp[:4]}-{timestamp[4:6]}-{timestamp[6:8]}",
                    android_min=None,
                    ref=url,
                    sha256=fetched.sha256 or "",
                )
            )
            continue
        text = _text(fetched.text)
        found = pattern.search(text) or fallback.search(text)
        snapshots.append(
            RequirementSnapshot(
                timestamp=timestamp,
                date=f"{timestamp[:4]}-{timestamp[4:6]}-{timestamp[6:8]}",
                android_min=found.group(1) if found else None,
                ref=url,
                sha256=fetched.sha256 or "",
            )
        )
    return [snapshot for snapshot in snapshots if snapshot.android_min]


def _version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split(".") if part.isdigit())


def _resolve_platform(
    version: str, android: dict[str, AndroidRelease]
) -> AndroidRelease | None:
    """机型库里的版本写法（8.0.0 / 6.0.1）对齐到平台记录（8.0 / 6.0）。"""
    if version in android:
        return android[version]
    parts = version.split(".")
    while parts:
        candidate = ".".join(parts)
        if candidate in android:
            return android[candidate]
        parts.pop()
    return None


def derive(
    versions: list[str],
    chrome: dict[int, ChromeRelease],
    android: dict[str, AndroidRelease],
    timeline: list[RequirementSnapshot],
) -> dict[str, MatrixDerivation]:
    """按「宽界优先、绝不猜」的口径推导每个 Android 版本的双向区间。"""
    ordered_chrome = sorted(chrome.values(), key=lambda item: item.released_at)
    derivations: dict[str, MatrixDerivation] = {}
    for version in versions:
        derivation = MatrixDerivation(version=version)
        platform = _resolve_platform(version, android)
        if platform is None:
            derivation.chrome_min_detail = "no_android_platform_record"
            derivation.chrome_max_detail = "no_android_platform_record"
            derivations[version] = derivation
            continue
        month_start = platform.released_month + "-01"
        for release in ordered_chrome:
            if release.released_at >= month_start:
                derivation.chrome_min = release.milestone
                derivation.chrome_min_ref = f"{release.ref} | {platform.ref}"
                derivation.chrome_min_sha = sha256_bytes(
                    f"{release.sha256}:{platform.sha256}".encode()
                )
                derivation.chrome_min_detail = (
                    f"首个不早于 Android {version} SDK Revision 1"
                    f"（{platform.released_month}）的 Chrome 稳定版 M{release.milestone}"
                    f"（{release.version}，{release.released_at}）"
                )
                break
        if derivation.chrome_min is None:
            derivation.chrome_min_detail = "no_chrome_release_after_platform_sdk"
        numeric = _version_tuple(version)
        # chrome_max：官方文档第一次把最低要求抬到比该版本更高时，取那天的 Chrome。
        for snapshot in sorted(timeline, key=lambda item: item.timestamp):
            if snapshot.android_min is None:
                continue
            if _version_tuple(snapshot.android_min) > numeric:
                candidates = [
                    release
                    for release in ordered_chrome
                    if release.released_at <= snapshot.date
                ]
                if candidates:
                    latest = candidates[-1]
                    derivation.chrome_max = latest.milestone
                    derivation.chrome_max_ref = snapshot.ref
                    derivation.chrome_max_sha = snapshot.sha256
                    derivation.chrome_max_detail = (
                        f"官方系统需求页 {snapshot.date} 快照已要求 Android"
                        f" {snapshot.android_min}+，当时最新稳定版 M{latest.milestone}"
                        "（上界偏宽：宁可少拦，不误杀）"
                    )
                else:
                    derivation.chrome_max_detail = "no_chrome_release_before_snapshot"
                break
        else:
            derivation.chrome_max_detail = "still_supported_by_current_docs"
        derivations[version] = derivation
    return derivations


def coverage_classes(rows: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    """按「有 min / 有 max / 都有 / 都缺」四类给出 Android 版本清单。"""
    classes: dict[str, list[str]] = {
        "both": [],
        "min_only": [],
        "max_only": [],
        "neither": [],
    }
    for version, entry in rows.items():
        has_min = isinstance(entry.get("chrome_min"), int)
        has_max = isinstance(entry.get("chrome_max"), int)
        if has_min and has_max:
            classes["both"].append(version)
        elif has_min:
            classes["min_only"].append(version)
        elif has_max:
            classes["max_only"].append(version)
        else:
            classes["neither"].append(version)
    for versions_of_class in classes.values():
        versions_of_class.sort(key=_version_tuple)
    return classes


def build_evidence_rows(
    derivations: dict[str, MatrixDerivation],
    *,
    chrome: dict[int, ChromeRelease],
    android: dict[str, AndroidRelease],
    timeline: list[RequirementSnapshot],
) -> list[dict[str, Any]]:
    """把推导结果拍成证据行：每版本两行（min/max）+ 三条来源清单行。"""
    rows: list[dict[str, Any]] = []
    generated_at = now_iso()
    for version, derivation in derivations.items():
        for bound, value, ref, sha, detail, license_text in (
            (
                "chrome_min",
                derivation.chrome_min,
                derivation.chrome_min_ref,
                derivation.chrome_min_sha,
                derivation.chrome_min_detail,
                CHROMEDASH_LICENSE + " + " + ANDROID_PLATFORMS_LICENSE,
            ),
            (
                "chrome_max",
                derivation.chrome_max,
                derivation.chrome_max_ref,
                derivation.chrome_max_sha,
                derivation.chrome_max_detail,
                CHROME_REQUIREMENTS_LICENSE,
            ),
        ):
            rows.append(
                {
                    "schema": EVIDENCE_SCHEMA,
                    "id": f"os:min_sdk_matrix:android-{version}",
                    "platform": "android",
                    "manufacturer": "",
                    "model": version,
                    "marketname": None,
                    "field": f"{FIELD_PREFIX}.{version}.{bound}",
                    "value": value,
                    "raw": None,
                    "source": "chromiumdash+android_platforms"
                    if bound == "chrome_min"
                    else "chrome_requirements_wayback",
                    "license": license_text,
                    "evidence_level": "derived",
                    "status": "ok" if isinstance(value, int) else "missing",
                    "detail": detail,
                    "ref": ref,
                    "sha256": sha,
                    "fetched_at": generated_at,
                    "cache": None,
                }
            )
    milestones = sorted(chrome.values(), key=lambda item: item.milestone)
    if milestones:
        rows.append(
            {
                "schema": EVIDENCE_SCHEMA,
                "id": "os:min_sdk_matrix:source:chromiumdash",
                "platform": "android",
                "manufacturer": "",
                "model": "chromiumdash",
                "field": f"{FIELD_PREFIX}.source.chromiumdash",
                "value": f"M{milestones[0].milestone}..M{milestones[-1].milestone}",
                "source": "chromiumdash",
                "license": CHROMEDASH_LICENSE,
                "evidence_level": "imported",
                "status": "ok",
                "detail": f"{len(milestones)} 个里程碑的首次稳定发布时间",
                "ref": CHROMEDASH_URL.format(milestone="*"),
                "sha256": sha256_bytes(
                    ":".join(
                        f"{item.milestone}={item.sha256}" for item in milestones
                    ).encode()
                ),
                "fetched_at": generated_at,
                "cache": None,
            }
        )
    if android:
        versions = sorted(android, key=_version_tuple)
        rows.append(
            {
                "schema": EVIDENCE_SCHEMA,
                "id": "os:min_sdk_matrix:source:android_platforms",
                "platform": "android",
                "manufacturer": "",
                "model": "android_platforms",
                "field": f"{FIELD_PREFIX}.source.android_platforms",
                "value": ",".join(versions),
                "source": "android_platforms",
                "license": ANDROID_PLATFORMS_LICENSE,
                "evidence_level": "imported",
                "status": "ok",
                "detail": f"{len(versions)} 个 Android 版本的 SDK Revision 1 年月",
                "ref": ANDROID_PLATFORMS_URL,
                "sha256": android[versions[0]].sha256,
                "fetched_at": generated_at,
                "cache": None,
            }
        )
    if timeline:
        rows.append(
            {
                "schema": EVIDENCE_SCHEMA,
                "id": "os:min_sdk_matrix:source:chrome_requirements_wayback",
                "platform": "android",
                "manufacturer": "",
                "model": "chrome_requirements_wayback",
                "field": f"{FIELD_PREFIX}.source.chrome_requirements_wayback",
                "value": ",".join(
                    f"{snapshot.date}:{snapshot.android_min}"
                    for snapshot in sorted(timeline, key=lambda item: item.timestamp)
                ),
                "source": "chrome_requirements_wayback",
                "license": CHROME_REQUIREMENTS_LICENSE,
                "evidence_level": "imported",
                "status": "ok",
                "detail": f"{len(timeline)} 次官方文档快照的「Android X or later」",
                "ref": CHROME_REQUIREMENTS_URL,
                "sha256": sha256_bytes(
                    ":".join(
                        snapshot.timestamp + (snapshot.sha256 or "")
                        for snapshot in timeline
                    ).encode()
                ),
                "fetched_at": generated_at,
                "cache": None,
            }
        )
    return rows


def models_android_versions(models_paths: list[str]) -> list[str]:
    """从机型库收集实际用到的 Android 版本，保证矩阵覆盖真实数据。"""
    versions: set[str] = set()
    for pattern in models_paths:
        for path in (
            sorted(Path().glob(pattern))
            if any(ch in pattern for ch in "*?[")
            else [Path(pattern)]
        ):
            if not path.is_file():
                continue
            for record in read_jsonl(path):
                for variant in (record.get("os") or {}).get("variants") or []:
                    version = str(variant.get("version") or "").strip()
                    if version and _version_tuple(version):
                        versions.add(version)
    return sorted(versions, key=_version_tuple)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chrome × Android 双向兼容矩阵采集器")
    parser.add_argument("--out", default=None, help="默认 specs/os/min_sdk_matrix.json")
    parser.add_argument(
        "--evidence", default=None, help="默认 specs/evidence/spec_db/<date>.jsonl"
    )
    parser.add_argument(
        "--models", action="append", default=None, help="机型库（可重复/通配）"
    )
    parser.add_argument("--first-milestone", type=int, default=40)
    parser.add_argument("--last-milestone", type=int, default=170)
    parser.add_argument("--rate", type=float, default=2.0)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--cache-dir", default=None)
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--specs-root", default=None)
    args = parser.parse_args(argv)

    specs_root = (
        Path(args.specs_root).expanduser() if args.specs_root else default_specs_root()
    )
    out = (
        Path(args.out).expanduser()
        if args.out
        else specs_root / "os" / "min_sdk_matrix.json"
    )
    evidence = (
        Path(args.evidence).expanduser()
        if args.evidence
        else specs_root
        / "evidence"
        / "spec_db"
        / f"{datetime.now().strftime('%Y%m%d')}.jsonl"
    )
    cache_dir = None
    if not args.no_cache:
        cache_dir = (
            Path(args.cache_dir).expanduser()
            if args.cache_dir
            else specs_root / "evidence" / "spec_db" / "cache"
        )
    client = HttpClient(
        rate_per_sec=args.rate,
        cache=CacheStore(cache_dir, 30 * 24 * 3600.0),
        dry_run=args.dry_run,
        timeout=args.timeout,
    )

    chrome = fetch_chrome_releases(
        client, first=args.first_milestone, last=args.last_milestone
    )
    platforms_fetch = client.fetch(ANDROID_PLATFORMS_URL, source="android_platforms")
    android = (
        parse_android_platforms(platforms_fetch.text, sha=platforms_fetch.sha256 or "")
        if platforms_fetch.ok
        else {}
    )
    timeline = fetch_requirement_timeline(client)

    models_patterns = args.models or [str(specs_root / "models" / "android.jsonl")]
    # 只登记机型库真实用到的版本；库为空时才退回平台记录（避免 8.0 与 8.0.0 这种重复键）。
    model_versions = models_android_versions(models_patterns)
    version_source = model_versions or list(android)
    versions = sorted(
        {
            version
            for version in version_source
            if _version_tuple(version)
            and _version_tuple(version)[0] >= MIN_ANDROID_VERSION
        },
        key=_version_tuple,
    )
    derivations = derive(versions, chrome, android, timeline)
    rows = {
        version: {"chrome_min": item.chrome_min, "chrome_max": item.chrome_max}
        for version, item in derivations.items()
    }
    classes = coverage_classes(rows)
    document = {
        "_meta": {
            "schema": "min-sdk-matrix/2",
            "generated_at": now_iso(),
            "semantics": "chrome_min/chrome_max = 该 Android 版本上可能出现的 Chrome 主版本区间；null = 官方出处拿不到，判定不拦",
            "sources": [
                {
                    "name": "chromiumdash",
                    "ref": CHROMEDASH_URL.format(milestone="*"),
                    "license": CHROMEDASH_LICENSE,
                },
                {
                    "name": "android_platforms",
                    "ref": ANDROID_PLATFORMS_URL,
                    "license": ANDROID_PLATFORMS_LICENSE,
                },
                {
                    "name": "chrome_requirements_wayback",
                    "ref": CHROME_REQUIREMENTS_URL,
                    "license": CHROME_REQUIREMENTS_LICENSE,
                },
            ],
            "granularity": "chrome_min 用 Android SDK Revision 1 的年月（偏宽）；chrome_max 用官方文档快照日期（上界偏宽）",
            "coverage": classes,
        },
        **rows,
    }
    if args.dry_run:
        print(
            f"[dry-run] Chrome 里程碑 {len(chrome)} 个 · Android 版本 {len(android)} 个 · 文档快照 {len(timeline)} 次"
        )
        print(
            f"[dry-run] 计划写入 {out}（{len(rows)} 个版本）与证据 {evidence}（{len(build_evidence_rows(derivations, chrome=chrome, android=android, timeline=timeline))} 行）"
        )
        for version, item in derivations.items():
            print(
                f"  {version:>3}  chrome_min={item.chrome_min} chrome_max={item.chrome_max}  {item.chrome_min_detail}"
            )
        print(f"[dry-run] 覆盖率分类: {json.dumps(classes, ensure_ascii=False)}")
        return 0

    out.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    if out.is_file() and out.read_text(encoding="utf-8") == payload:
        print(f"矩阵未变: {out}")
    else:
        out.write_text(payload, encoding="utf-8")
        print(f"矩阵已写: {out}")
    written, duplicates = append_jsonl(
        evidence,
        build_evidence_rows(
            derivations, chrome=chrome, android=android, timeline=timeline
        ),
    )
    print(f"证据: {evidence} 写入 {written} 行（重复跳过 {duplicates}）")
    print(f"覆盖率分类: {json.dumps(classes, ensure_ascii=False)}")
    counts = Counter(
        "both"
        if entry["chrome_min"] and entry["chrome_max"]
        else "min_only"
        if entry["chrome_min"]
        else "max_only"
        if entry["chrome_max"]
        else "neither"
        for entry in rows.values()
    )
    print(f"分类计数: {dict(counts)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
