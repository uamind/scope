#!/usr/bin/env python3
"""机型规格采集器：把「机型 → 物理分辨率 / 密度 / SoC / GPU」采成可追溯的证据行。

计划书 docs/plans/2026-11-25-kunkun-device-spec-registry-plan.md 的 §6.1（S3 交付）。
本脚本只往 specs/evidence/ 写证据，不改 specs/models/ 的机型库本体，也不改运行时逻辑。

三条硬口径（计划书 §3.2 / §6.1 / §6.3）：

1. 缺数据就是 null：源没给这个字段就落一条 status=missing 的行（value=null），
   绝不填默认值、绝不从别的字段反推。典型例子：PhoneDB 只给物理 PPI（Pixel Density
   526 PPI），不给 Android 逻辑密度（ro.sf.lcd_density），所以 density_dpi 落
   missing + detail=source_reports_ppi_only，不拿 PPI 四舍五入成密度桶。
2. 逐字段独立落证据：每个 (机型, 字段, 源) 一行，带 source / ref / sha256 /
   fetched_at，不做「整条记录覆盖」；同一份原始响应被多个字段引用时共用一个 sha256。
3. 多源冲突不猜：同一 (机型, 字段) 出现两个不同规范值时，写一条 status=conflict
   的行（value=null，candidates 列出全部候选与各自的 sha256），并把条目追加进人工
   队列 specs/evidence/spec_db/conflicts-<YYYYMMDD>.jsonl；不按「更可信」偷偷挑一个。

频控 / 缓存 / dry-run：

* 频控：按域名限速（--rate，默认 1.0 请求/秒/域名）；间隔计算用注入的 clock/sleep，
  测试里换假时钟即可断言间隔，不需要真的等待。
* 缓存：原始响应按 <cache>/<source>/<sha1>.json 落盘，命中缓存不再请求（--cache-ttl
  默认 7 天，--no-cache 关闭）。缓存里是「同一份字节 + 同一个 sha256」，所以重复运行
  写出的证据行逐字节相同，天然可复现。
* --dry-run：零网络、零写盘。缓存只读；命中缓存的机型打印「将写入的行」，未命中的
  打印「将请求的 URL」。不发请求、不建目录、不写缓存、不写证据。

用法：

    # 只看计划：不联网、不建目录（验收口径）
    uv run python scripts/collect_device_specs.py --models 'specs/models/*.jsonl' --dry-run

    # 真采：证据落 specs/evidence/spec_db/<YYYYMMDD>.jsonl
    uv run python scripts/collect_device_specs.py --models 'specs/models/*.jsonl'

    # 抽样侦察：50 个机型打各源，覆盖率原始数据落 evidence
    uv run python scripts/collect_device_specs.py --recon --recon-sample 50 \
        --sample-from-library js/DeviceDataDecode.json \
        --recon-json specs/evidence/spec_db/20261125.recon.json

退出码：0 = 跑完（含全部 miss，miss 是数据结论不是错误）；2 = 参数/环境错误
（未知源、源不可用于采集、没有机型、--recon 与 --dry-run 同时给）；1 = 写盘失败。
"""

from __future__ import annotations

import argparse
import base64
import dataclasses
import glob
import hashlib
import html
import json
import random
import re
import ssl
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.spec_registry import default_specs_root, read_jsonl

#: 证据行的 schema 标记：证据文件只增不改，靠这个串区分版本。
EVIDENCE_SCHEMA = "spec-evidence/1"

#: 采集字段（本脚本的产出全集）。identity.* 不落字段行，只进 __source__ 汇总行。
SPEC_FIELDS: tuple[str, ...] = (
    "display.physical.width_px",
    "display.physical.height_px",
    "display.physical.density_dpi",
    "display.physical.ppi",
    "soc.chipset",
    "soc.gpu",
)

#: 每个 (机型, 源) 都落一条汇总行，字段名固定为 __source__：一眼看出这台机查到没有。
SOURCE_FIELD = "__source__"

#: 证据等级（计划书 §6.3）：采集器只产出 imported（上游库/公开规格页），不产出 measured。
EVIDENCE_LEVEL = "imported"

#: 默认 UA：写清楚是什么在请求谁，方便源站识别（不伪装成浏览器）。
DEFAULT_USER_AGENT = (
    "KunKun-spec-collector/1.0 (device spec evidence collector; "
    "contact: repo owner; +https://github.com/)"
)

#: device_faker_config 是 MIT（LICENSE-MIT）；计划书 §十 要 pin commit，S2 会把 pin 写进
#: specs/pinned.json。本脚本的 ref 可由 --device-faker-ref 覆盖，默认分支 main。
DEVICE_FAKER_REPO = "Seyud/device_faker_config"
DEVICE_FAKER_REF = "main"
DEVICE_FAKER_BUNDLE = "dist/templates.toml"
DEVICE_FAKER_LICENSE = "MIT"

PHONEDB_LICENSE = "proprietary (PhoneDB 站点条款：内容归 PhoneDB，禁止再分发/批量镜像)"
GSMARENA_LICENSE = "proprietary (GSMArena 站点条款：禁止抓取/再分发)"
DEVICESPECIFICATIONS_LICENSE = (
    "proprietary (DeviceSpecifications 站点条款：禁止抓取/再分发)"
)
KIMOVIL_LICENSE = "proprietary (Kimovil 站点条款：禁止抓取/再分发)"
WIKIPEDIA_LICENSE = "CC BY-SA 4.0 (Wikipedia / MediaWiki API)"
PLAY_CATALOG_LICENSE = (
    "Google 公开数据集（Play Console supported_devices.csv，仅身份字段）"
)
LOCAL_LICENSE = "由 --local-license 指定（本地镜像/人工整理；默认 unknown）"

#: 反爬/人机校验标记：命中判 blocked，不算 miss（侦察报告要区分这两件事）。
BOT_CHECK_MARKERS = (
    "Turnstile check",
    "challenges.cloudflare.com",
    "Just a moment",
    "cf-browser-verification",
    "Attention Required",
    "Enable JavaScript and cookies to continue",
)

#: 侦察模式的字段嗅探器：只看源站页面里有没有这几类值，不做语义解析，
#: 这样各源覆盖率是可比的（同一组正则、同一批机型）。
PROBE_PATTERNS: Mapping[str, re.Pattern[str]] = {
    "display.physical.width_px": re.compile(r"\b(\d{3,4})\s*[x×]\s*(\d{3,4})\b"),
    "display.physical.ppi": re.compile(r"\b(\d{3})\s*(?:ppi|PPI)\b"),
    "soc.chipset": re.compile(
        r"\b(Snapdragon|Dimensity|Exynos|Kirin|Tensor|Unisoc|Helio|Tiger)\b",
        re.IGNORECASE,
    ),
    "soc.gpu": re.compile(r"\b(Adreno|Mali|Maleoon|PowerVR|Immortalis|Xclipse)\b"),
}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def now_iso() -> str:
    """本地时区的 ISO 时间（带偏移）；证据里的 fetched_at 一律用它。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def text_from_html(payload: str) -> str:
    """去掉 script/style 与标签，返回可嗅探的纯文本（不引入解析器依赖）。"""
    payload = re.sub(
        r"<script\b.*?</script>", " ", payload, flags=re.DOTALL | re.IGNORECASE
    )
    payload = re.sub(
        r"<style\b.*?</style>", " ", payload, flags=re.DOTALL | re.IGNORECASE
    )
    payload = re.sub(r"<[^>]+>", " ", payload)
    return collapse_ws(html.unescape(payload))


def decode_body(body: bytes) -> str:
    for encoding in ("utf-8", "gb18030", "latin-1"):
        try:
            return body.decode(encoding)
        except UnicodeDecodeError:
            continue
    return body.decode("utf-8", "replace")


def looks_blocked(text: str) -> str | None:
    """命中反爬标记就返回标记本身，供证据行的 detail 用。"""
    lowered = text.lower()
    for marker in BOT_CHECK_MARKERS:
        if marker.lower() in lowered:
            return marker
    return None


# ---------------------------------------------------------------------------
# 机型目标
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class ModelTarget:
    """一行 specs/models/*.jsonl 塌成采集器需要的最小信息。"""

    id: str
    manufacturer: str
    brand: str
    model: str
    marketname: str | None
    platform: str = "android"

    @property
    def query_name(self) -> str:
        """搜索用名字：优先市场名，其次机型串（不同源的索引习惯不同）。"""
        return self.marketname or self.model


def target_from_record(
    record: Mapping[str, Any], *, source_path: Path
) -> ModelTarget | None:
    """从机型规范记录取 identity.model；缺失或非 Android 即跳过（不猜型号）。"""
    platform = str(record.get("platform") or "").strip()
    if platform and platform != "android":
        # 计划书 §十一 决策 1：iOS 规格写死公开值，不建 iOS 采集器。
        return None
    identity = record.get("identity") or {}
    if not isinstance(identity, Mapping):
        return None
    model = str(identity.get("model") or "").strip()
    if not model:
        return None
    record_id = str(record.get("id") or f"android:unknown:{model.casefold()}")
    return ModelTarget(
        id=record_id,
        manufacturer=str(identity.get("manufacturer") or "").strip(),
        brand=str(identity.get("brand") or "").strip(),
        model=model,
        marketname=str(identity.get("marketname") or "").strip() or None,
        platform="android",
    )


def expand_model_paths(patterns: Sequence[str]) -> list[Path]:
    """把 --models 的路径/通配展开成文件列表（去重、保序、只留存在的文件）。"""
    seen: dict[str, None] = {}
    for pattern in patterns:
        matches = sorted(glob.glob(pattern, recursive=True))
        if not matches and Path(pattern).is_file():
            matches = [pattern]
        for match in matches:
            path = Path(match)
            if path.is_file():
                seen.setdefault(str(path), None)
    return [Path(item) for item in seen]


def load_targets(patterns: Sequence[str]) -> tuple[list[ModelTarget], list[str]]:
    """读 specs/models/*.jsonl，返回 (去重后的机型目标, 跳过原因)。"""
    targets: list[ModelTarget] = []
    skipped: list[str] = []
    seen: set[str] = set()
    for path in expand_model_paths(patterns):
        for index, record in enumerate(read_jsonl(path), start=1):
            target = target_from_record(record, source_path=path)
            if target is None:
                platform = str(record.get("platform") or "?")
                skipped.append(
                    f"{path.name}#{index}: platform={platform}（iOS 写死不采集）"
                )
                continue
            key = target.id.casefold()
            if key in seen:
                continue
            seen.add(key)
            targets.append(target)
    return targets, skipped


_UA_ANDROID = re.compile(r"\(Linux; Android ([0-9.]+); (.*?)\)")
_UA_LANGUAGE = re.compile(r"^[a-zA-Z]{2}(-[A-Za-z0-9]{2,8})*$")
_UA_NOISE = ("HarmonyOS", "HMSCore", "GMSCore", "OpenHarmony")


def models_from_library(path: str | Path) -> list[str]:
    """从现有设备库的 UA 里抽 Android 机型串（侦察抽样用，只读）。

    抽取规则：在 (Linux; Android {n}; …) 里去掉 Build/… 之后，取最后一个有意义的段
    （跳过语言标记、wv、HarmonyOS/HMSCore/GMSCore 这类非机型段）；按出现次数降序、
    机型升序稳定排序，保证同一份设备库每次得到同一串机型。
    """
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    counter: Counter[str] = Counter()
    for mode in (document.get("modes") or {}).values():
        for record in mode.get("android") or []:
            match = _UA_ANDROID.search(str(record.get("userAgent") or ""))
            if match is None:
                continue
            parts: list[str] = []
            for part in match.group(2).split(";"):
                piece = part.strip()
                if " Build/" in piece:
                    piece = piece.split(" Build/")[0].strip()
                parts.append(piece)
            keep = [
                part
                for part in parts
                if part
                and part != "wv"
                and not any(noise in part for noise in _UA_NOISE)
                and not _UA_LANGUAGE.match(part)
            ]
            if keep:
                counter[keep[-1]] += 1
    return [
        model
        for model, _count in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    ]


# ---------------------------------------------------------------------------
# 频控 + 缓存 + 传输
# ---------------------------------------------------------------------------


class DryRunNetworkError(RuntimeError):
    """--dry-run 下有人真的想发请求：实现缺陷，直接炸出来。"""


@dataclasses.dataclass
class FetchResult:
    """一次取数（或一次缓存命中）的结果；sha256/fetched_at 永远指向原始字节。"""

    ok: bool
    ref: str
    status: int | None = None
    body: bytes | None = None
    sha256: str | None = None
    fetched_at: str | None = None
    from_cache: bool = False
    error: str | None = None

    @property
    def text(self) -> str:
        return decode_body(self.body or b"")

    @property
    def cache_marker(self) -> str:
        if self.error == "dry_run_no_network":
            return "dry_run"
        return "hit" if self.from_cache else "miss"


class RateLimiter:
    """按域名限速：同一域名两次请求之间至少间隔 1/rate 秒。"""

    def __init__(
        self,
        rate_per_sec: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate_per_sec <= 0:
            raise ValueError("rate 必须 > 0")
        self.rate_per_sec = float(rate_per_sec)
        self.interval = 1.0 / float(rate_per_sec)
        self._clock = clock
        self._sleep = sleep
        self._last: dict[str, float] = {}
        self.sleeps: list[float] = []

    def wait(self, host: str) -> None:
        now = self._clock()
        last = self._last.get(host)
        if last is not None:
            delay = self.interval - (now - last)
            if delay > 0:
                self.sleeps.append(delay)
                self._sleep(delay)
                now = self._clock()
        self._last[host] = now


def _aia_context(host: str) -> ssl.SSLContext | None:
    """补全服务端缺失的中间证书后再验证：不关校验，只把链补齐。

    phonedb.net 这类站点只发叶子证书（链里重复发两次叶子、缺 RapidSSL 中间证书），
    OpenSSL 报 unable to get local issuer certificate，而 macOS curl 能过。
    做法：读叶子证书的 AIA CA Issuers 地址，取回中间证书，连同系统 CA 一起装进
    新的 SSLContext —— 证书校验仍然是开的。
    """
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives.serialization import Encoding
        from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID
    except ImportError:  # pragma: no cover - cryptography 是既有依赖
        return None
    try:
        pem = ssl.get_server_certificate((host, 443), timeout=10)
        leaf = x509.load_pem_x509_certificate(pem.encode("ascii"))
        aia = leaf.extensions.get_extension_for_oid(
            ExtensionOID.AUTHORITY_INFORMATION_ACCESS
        ).value
    except (OSError, ValueError, ssl.SSLError, urllib.error.URLError):
        return None
    issuers = [
        str(access.access_location.value)
        for access in aia
        if access.access_method == AuthorityInformationAccessOID.CA_ISSUERS
    ]
    if not issuers:
        return None
    try:
        import certifi

        context = ssl.create_default_context(cafile=certifi.where())
    except ImportError:  # pragma: no cover
        context = ssl.create_default_context()
    candidates: list[str] = []
    for url in issuers:
        candidates.append(url)
        candidates.append(url.replace("http://", "https://"))
        if "rapidssl" in url:
            # RapidSSL 的 AIA 主机经常拒连；DigiCert 官方证书库放同一张中间证书。
            candidates.append(
                "https://cacerts.digicert.com/" + url.rsplit("/", 1)[-1]
            )
    for url in candidates:
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                payload = response.read()
        except (OSError, ssl.SSLError, urllib.error.URLError):
            continue  # 拿不到中间证书就放弃补链，交给上层报 SSL 错误
        try:
            issuer = x509.load_der_x509_certificate(payload)
        except ValueError:
            try:
                issuer = x509.load_pem_x509_certificate(payload)
            except ValueError:
                continue
        context.load_verify_locations(
            cadata=issuer.public_bytes(Encoding.PEM).decode("ascii")
        )
        return context
    return None


_AIA_CONTEXTS: dict[str, ssl.SSLContext | None] = {}


def default_transport(
    url: str,
    method: str,
    data: bytes | None,
    headers: Mapping[str, str],
    timeout: float,
) -> tuple[int, bytes]:
    """stdlib urllib 传输层（零新依赖）；HTTPError 也带 body，交给上层判 blocked。

    服务端链不完整（只发叶子证书）时，用 AIA 补回中间证书后再验证一次；
    校验不关，只是把链补全（phonedb.net 就是这种服务端）。
    """
    request = urllib.request.Request(
        url, data=data, method=method, headers=dict(headers)
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:  # 4xx/5xx 也是「源的回答」，保留 body
        return int(exc.code), exc.read() or b""
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        if not isinstance(reason, ssl.SSLCertVerificationError):
            raise
        host = urllib.parse.urlsplit(url).netloc.split(":")[0]
        if host not in _AIA_CONTEXTS:
            _AIA_CONTEXTS[host] = _aia_context(host)
        fixed = _AIA_CONTEXTS[host]
        if fixed is None:
            raise
        with urllib.request.urlopen(
            request, timeout=timeout, context=fixed
        ) as response:
            return int(response.status), response.read()


class CacheStore:
    """原始响应的磁盘缓存：一份字节 + 一个 sha256 + 一个 fetched_at。"""

    def __init__(self, directory: Path | None, ttl_seconds: float) -> None:
        self.directory = directory
        self.ttl = timedelta(seconds=ttl_seconds)

    def path_for(self, source: str, key: str) -> Path | None:
        if self.directory is None:
            return None
        return self.directory / source / f"{key}.json"

    @staticmethod
    def key_for(url: str, method: str, data: bytes | None) -> str:
        digest = hashlib.sha1()
        digest.update(method.encode())
        digest.update(b"\n")
        digest.update(url.encode())
        digest.update(b"\n")
        digest.update(data or b"")
        return digest.hexdigest()

    def load(self, source: str, key: str) -> FetchResult | None:
        path = self.path_for(source, key)
        if path is None or not path.is_file():
            return None
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            body = base64.b64decode(entry["body"])
            fetched_at = str(entry["fetched_at"])
            digest = str(entry["sha256"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if sha256_bytes(body) != digest:
            # 缓存被改过：当作没有缓存，重新取（不静默用坏字节）。
            return None
        try:
            fetched = datetime.fromisoformat(fetched_at)
        except ValueError:
            return None
        if datetime.now().astimezone() - fetched > self.ttl:
            return None
        return FetchResult(
            ok=True,
            ref=str(entry.get("url") or ""),
            status=entry.get("status"),
            body=body,
            sha256=digest,
            fetched_at=fetched_at,
            from_cache=True,
        )

    def store(self, source: str, key: str, result: FetchResult) -> None:
        path = self.path_for(source, key)
        if path is None or result.body is None or result.sha256 is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "url": result.ref,
            "status": result.status,
            "fetched_at": result.fetched_at,
            "sha256": result.sha256,
            "body": base64.b64encode(result.body).decode("ascii"),
        }
        path.write_text(
            json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8"
        )


class HttpClient:
    """带频控与缓存的取数器；--dry-run 下只允许读缓存。"""

    def __init__(
        self,
        *,
        rate_per_sec: float = 1.0,
        cache: CacheStore | None = None,
        dry_run: bool = False,
        timeout: float = 20.0,
        max_bytes: int = 12_000_000,
        user_agent: str = DEFAULT_USER_AGENT,
        transport: Callable[..., tuple[int, bytes]] | None = None,
        limiter: RateLimiter | None = None,
    ) -> None:
        self.dry_run = dry_run
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.user_agent = user_agent
        self.cache = cache
        self.transport = transport or default_transport
        self.limiter = limiter or RateLimiter(rate_per_sec)
        self.requests: list[tuple[str, str, str]] = []
        self.planned: list[str] = []
        self.cache_hits = 0
        self.errors = 0
        self.bytes_downloaded = 0

    def fetch(
        self,
        url: str,
        *,
        source: str,
        method: str = "GET",
        data: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> FetchResult:
        cache = self.cache
        key = CacheStore.key_for(url, method, data)
        if cache is not None:
            cached = cache.load(source, key)
            if cached is not None:
                self.cache_hits += 1
                return cached
        if self.dry_run:
            # 真·零网络：连传输层都不碰，只记一条「本来会请求什么」。
            self.planned.append(url)
            return FetchResult(ok=False, ref=url, error="dry_run_no_network")
        host = urllib.parse.urlsplit(url).netloc
        self.limiter.wait(host)
        request_headers = {"User-Agent": self.user_agent, "Accept": "*/*"}
        if headers:
            request_headers.update(headers)
        try:
            status, body = self.transport(
                url, method, data, request_headers, self.timeout
            )
        except DryRunNetworkError:
            raise
        except Exception as exc:  # noqa: BLE001 - 边界层：任何传输异常都要落进证据，不能吞
            # 网络层异常记成一次失败，不吞掉机型
            self.errors += 1
            return FetchResult(ok=False, ref=url, error=f"{type(exc).__name__}: {exc}")
        self.requests.append((source, method, url))
        if len(body) > self.max_bytes:
            self.errors += 1
            return FetchResult(
                ok=False,
                ref=url,
                status=status,
                error=f"payload_too_large>{self.max_bytes}",
            )
        self.bytes_downloaded += len(body)
        result = FetchResult(
            ok=200 <= status < 400,
            ref=url,
            status=status,
            body=body,
            sha256=sha256_bytes(body),
            fetched_at=now_iso(),
        )
        if result.ok and cache is not None:
            cache.store(source, key, result)
        elif not result.ok:
            self.errors += 1
            result.error = f"http_{status}"
        return result


# ---------------------------------------------------------------------------
# 适配器
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class SourceMeta:
    """源的「身份证」：名称、许可、能不能进生产采集。"""

    name: str
    title: str
    license: str
    homepage: str
    collectable: bool
    spec_fields: tuple[str, ...] = ()
    identity_fields: tuple[str, ...] = ()
    notes: str = ""


@dataclasses.dataclass
class Observation:
    """一个字段的一次观测：值 + 原始片段 + 是否缺席。"""

    field: str
    value: int | float | str | None
    raw: str | None = None
    status: str = "ok"
    detail: str | None = None


@dataclasses.dataclass
class SourceResult:
    """一个 (机型, 源) 的结果；status 区分 ok / unresolved / blocked / error。"""

    status: str
    detail: str | None
    ref: str | None = None
    sha256: str | None = None
    fetched_at: str | None = None
    cache: str | None = None
    identity: dict[str, Any] = dataclasses.field(default_factory=dict)
    observations: dict[str, Observation] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class ProbeOutcome:
    """侦察结果：源站能不能解析出这台机、解析出了哪几类字段。"""

    resolved: bool
    spec_fields: tuple[str, ...] = ()
    identity: bool = False
    note: str | None = None
    ref: str | None = None
    sha256: str | None = None


class Source:
    """采集源基类：collectable 的源实现 observe()，侦察专用源覆盖 probe()。"""

    meta: SourceMeta

    def observe(self, target: ModelTarget, client: HttpClient) -> SourceResult:
        raise NotImplementedError

    def probe(self, target: ModelTarget, client: HttpClient) -> ProbeOutcome:
        result = self.observe(target, client)
        fields = tuple(
            field
            for field, observation in result.observations.items()
            if observation.status == "ok" and observation.value is not None
        )
        return ProbeOutcome(
            resolved=result.status == "ok",
            spec_fields=fields,
            identity=bool(result.identity),
            note=result.detail or result.status,
            ref=result.ref,
            sha256=result.sha256,
        )


def canonical_compare_key(field: str, value: Any) -> str:
    """冲突判定用的规范化键：数值比数值，文本去厂商前缀后比文本。

    只做「同一件事的不同写法」的归一（Qualcomm Adreno 750 与 Adreno 750），
    不做「看起来差不多」的模糊合并 —— 拿不准就让它进人工队列。
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"num:{float(value)}"
    text = collapse_ws(str(value)).casefold()
    prefixes = {
        "soc.gpu": ("qualcomm ", "arm ", "samsung ", "mediatek "),
        "soc.chipset": (
            "qualcomm ",
            "mediatek ",
            "samsung ",
            "hisilicon ",
            "huawei ",
            "google ",
        ),
    }.get(field, ())
    for prefix in prefixes:
        text = text.removeprefix(prefix)
    return f"text:{text}"


class PhoneDbSource(Source):
    """PhoneDB（POST 搜索 + 设备页解析）：实测唯一可自动化的规格源。

    给：分辨率、物理 PPI、SoC、GPU 控制器。不给：Android 逻辑密度（density_dpi），
    所以那一格永远是 missing —— 这是数据结论，不是实现偷懒。
    """

    meta = SourceMeta(
        name="phonedb",
        title="PhoneDB 机型规格页",
        license=PHONEDB_LICENSE,
        homepage="https://phonedb.net/",
        collectable=True,
        spec_fields=(
            "display.physical.width_px",
            "display.physical.height_px",
            "display.physical.ppi",
            "soc.chipset",
            "soc.gpu",
        ),
        identity_fields=("identity.marketname",),
        notes="POST index.php?m=device&s=list 搜索，再解析设备页文本；内容受版权保护，"
        "证据仅本地留存、不进发行物。",
    )

    search_url = "https://phonedb.net/index.php?m=device&s=list"
    page_prefix = "https://phonedb.net/"

    _LINK = re.compile(
        r'<a title="([^"]{0,240})"\s+href="(index\.php\?m=device&id=\d+)'
    )
    _RESOLUTION = re.compile(r"Resolution\s+(\d{3,5})\s*[x×]\s*(\d{3,5})")
    _PPI = re.compile(r"Pixel Density\s+(\d{2,4})\s*PPI")
    # PhoneDB 的片段是 "CPU Clock 3300 MHz CPU Qualcomm Snapdragon 8 Gen 3 …,"：
    # 必须跳过前面的 "CPU Clock …"，否则 chipset 会带上 "Clock 3300 MHz CPU" 前缀。
    _CPU = re.compile(r"CPU\s+(?!Clock\b)(.+?),\s*(?:19|20)\d{2}")
    _CONTROLLER = re.compile(
        r"Graphical Controller\s+(.+?)\s*(?:GPU Clock|Clock|Graphical)"
    )

    def observe(self, target: ModelTarget, client: HttpClient) -> SourceResult:
        payload = urllib.parse.urlencode({"search_exp": target.model}).encode()
        search = client.fetch(
            self.search_url,
            source=self.meta.name,
            method="POST",
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if not search.ok:
            return SourceResult(
                status="error",
                detail=search.error or "search_failed",
                ref=search.ref,
                sha256=search.sha256,
                fetched_at=search.fetched_at,
                cache=search.cache_marker,
            )
        blocked = looks_blocked(search.text)
        if blocked:
            return SourceResult(
                status="blocked",
                detail=f"bot_check:{blocked}",
                ref=search.ref,
                sha256=search.sha256,
                fetched_at=search.fetched_at,
                cache=search.cache_marker,
            )
        candidate = self._pick_candidate(search.text, target.model)
        if candidate is None:
            return SourceResult(
                status="unresolved",
                detail="model_not_found",
                ref=search.ref,
                sha256=search.sha256,
                fetched_at=search.fetched_at,
                cache=search.cache_marker,
            )
        title, href = candidate
        page = client.fetch(self.page_prefix + href, source=self.meta.name)
        if not page.ok:
            return SourceResult(
                status="error",
                detail=page.error or "page_failed",
                ref=page.ref,
                sha256=page.sha256,
                fetched_at=page.fetched_at,
                cache=page.cache_marker,
            )
        observations = self.parse_page(text_from_html(page.text))
        observations["display.physical.density_dpi"] = Observation(
            field="display.physical.density_dpi",
            value=None,
            status="missing",
            detail="source_reports_ppi_only",
        )
        return SourceResult(
            status="ok",
            detail=None,
            ref=page.ref,
            sha256=page.sha256,
            fetched_at=page.fetched_at,
            cache=page.cache_marker,
            identity={"marketname": title, "page": page.ref},
            observations=observations,
        )

    def _pick_candidate(self, markup: str, model: str) -> tuple[str, str] | None:
        """搜索结果里挑「标题含该机型串」的第一条；没有就 None（不挑相似型号）。"""
        needle = model.casefold()
        for match in self._LINK.finditer(markup):
            title, href = match.group(1), match.group(2)
            if needle in title.casefold():
                return collapse_ws(title), href
        return None

    def parse_page(self, text: str) -> dict[str, Observation]:
        """从设备页纯文本里抽字段；抽不到就是 missing，不填默认值。"""
        observations: dict[str, Observation] = {}
        resolution = self._RESOLUTION.search(text)
        if resolution:
            raw = collapse_ws(resolution.group(0))
            observations["display.physical.width_px"] = Observation(
                "display.physical.width_px", int(resolution.group(1)), raw=raw
            )
            observations["display.physical.height_px"] = Observation(
                "display.physical.height_px", int(resolution.group(2)), raw=raw
            )
        else:
            for field in ("display.physical.width_px", "display.physical.height_px"):
                observations[field] = Observation(
                    field, None, status="missing", detail="no_resolution"
                )
        ppi = self._PPI.search(text)
        if ppi:
            observations["display.physical.ppi"] = Observation(
                "display.physical.ppi", int(ppi.group(1)), raw=collapse_ws(ppi.group(0))
            )
        else:
            observations["display.physical.ppi"] = Observation(
                "display.physical.ppi", None, status="missing", detail="no_ppi"
            )
        chipset = self._CPU.search(text)
        if chipset:
            observations["soc.chipset"] = Observation(
                "soc.chipset",
                collapse_ws(chipset.group(1)),
                raw=collapse_ws(chipset.group(0)),
            )
        else:
            observations["soc.chipset"] = Observation(
                "soc.chipset", None, status="missing", detail="no_cpu_field"
            )
        controller = self._CONTROLLER.search(text)
        if controller:
            observations["soc.gpu"] = Observation(
                "soc.gpu",
                collapse_ws(controller.group(1)),
                raw=collapse_ws(controller.group(0)),
            )
        else:
            observations["soc.gpu"] = Observation(
                "soc.gpu", None, status="missing", detail="no_graphical_controller"
            )
        return observations


class DeviceFakerConfigSource(Source):
    """device_faker_config（MIT）：只给身份（brand/model/marketname/device/product）。

    它是 S2 的身份源；在 S3 里是「规格覆盖 0%」的对照项 —— 报告必须写清，
    否则容易被误当成规格库。
    """

    meta = SourceMeta(
        name="device_faker_config",
        title="device_faker_config 模板库（dist/templates.toml 单文件 bundle）",
        license=DEVICE_FAKER_LICENSE,
        homepage=f"https://github.com/{DEVICE_FAKER_REPO}",
        collectable=True,
        spec_fields=(),
        identity_fields=(
            "identity.brand",
            "identity.model",
            "identity.marketname",
            "identity.device",
            "identity.product",
        ),
        notes="MIT；只含身份字段，没有任何屏幕/SoC 数据。",
    )

    def __init__(self, *, ref: str = DEVICE_FAKER_REF) -> None:
        self.ref = ref
        self._bundle: dict[str, dict[str, Any]] | None = None
        self._bundle_ref: str | None = None
        self._bundle_sha: str | None = None
        self._bundle_at: str | None = None
        self._bundle_cache: str | None = None
        self._failure: SourceResult | None = None

    @property
    def url(self) -> str:
        return f"https://raw.githubusercontent.com/{DEVICE_FAKER_REPO}/{self.ref}/{DEVICE_FAKER_BUNDLE}"

    def load_bundle(self, client: HttpClient) -> dict[str, dict[str, Any]] | None:
        """取并解析一次 bundle（单文件 911 个模板），失败只记一次。"""
        if self._bundle is not None:
            return self._bundle
        if self._failure is not None:
            return None
        fetched = client.fetch(self.url, source=self.meta.name)
        if not fetched.ok or fetched.body is None:
            self._failure = SourceResult(
                status="error",
                detail=fetched.error or "bundle_failed",
                ref=fetched.ref,
                sha256=fetched.sha256,
                fetched_at=fetched.fetched_at,
                cache=fetched.cache_marker,
            )
            return None
        try:
            document = tomllib.loads(fetched.text)
        except tomllib.TOMLDecodeError as exc:
            self._failure = SourceResult(
                status="error",
                detail=f"toml_decode:{exc}",
                ref=fetched.ref,
                sha256=fetched.sha256,
                fetched_at=fetched.fetched_at,
                cache=fetched.cache_marker,
            )
            return None
        templates = document.get("templates") or {}
        self._bundle = {
            str(name): dict(body)
            for name, body in templates.items()
            if isinstance(body, Mapping)
        }
        self._bundle_ref = fetched.ref
        self._bundle_sha = fetched.sha256
        self._bundle_at = fetched.fetched_at
        self._bundle_cache = fetched.cache_marker
        return self._bundle

    def observe(self, target: ModelTarget, client: HttpClient) -> SourceResult:
        bundle = self.load_bundle(client)
        if bundle is None:
            assert self._failure is not None
            return self._failure
        match = self._find(bundle, target)
        if match is None:
            return SourceResult(
                status="unresolved",
                detail="model_not_found",
                ref=self._bundle_ref,
                sha256=self._bundle_sha,
                fetched_at=self._bundle_at,
                cache=self._bundle_cache,
            )
        return SourceResult(
            status="ok",
            detail="identity_only",
            ref=self._bundle_ref,
            sha256=self._bundle_sha,
            fetched_at=self._bundle_at,
            cache=self._bundle_cache,
            identity={
                "brand": match.get("brand"),
                "model": match.get("model"),
                "marketname": match.get("marketname"),
                "device": match.get("device"),
                "product": match.get("product"),
            },
        )

    @staticmethod
    def _find(
        bundle: Mapping[str, Mapping[str, Any]], target: ModelTarget
    ) -> Mapping[str, Any] | None:
        wanted = target.model.casefold()
        for body in bundle.values():
            if str(body.get("model") or "").casefold() == wanted:
                return body
        return None


class LocalJsonlSource(Source):
    """本地 JSONL 镜像（离线夹具 / 人工整理 / 未来的 pin 快照）。

    行格式二选一：
      {"model": "24117RK2CC", "display.physical.width_px": 1220, "soc.chipset": "..."}
      {"model": "24117RK2CC", "display": {"physical": {"width_px": 1220}}}
    """

    def __init__(
        self, path: str | Path, *, name: str, license: str = LOCAL_LICENSE
    ) -> None:
        self.path = Path(path)
        self.meta = SourceMeta(
            name=name,
            title=f"本地 JSONL 镜像 {self.path.name}",
            license=license,
            homepage=str(self.path),
            collectable=True,
            spec_fields=SPEC_FIELDS,
            identity_fields=("identity.marketname",),
            notes="离线源：ref 指向本地文件与行号，sha256 是文件摘要，不涉及网络。",
        )
        self._rows: list[dict[str, Any]] | None = None
        self._sha: str | None = None
        self._fetched_at: str | None = None

    def _load_rows(self) -> list[dict[str, Any]]:
        if self._rows is None:
            self._rows = read_jsonl(self.path)
            self._sha = sha256_bytes(self.path.read_bytes())
            self._fetched_at = (
                datetime.fromtimestamp(self.path.stat().st_mtime)
                .astimezone()
                .isoformat(timespec="seconds")
            )
        return self._rows

    def observe(self, target: ModelTarget, client: HttpClient) -> SourceResult:
        rows = self._load_rows()
        wanted = target.model.casefold()
        for index, row in enumerate(rows, start=1):
            if str(row.get("model") or "").casefold() != wanted:
                continue
            observations: dict[str, Observation] = {}
            for field in SPEC_FIELDS:
                value, raw = self._lookup(row, field)
                if value is None:
                    observations[field] = Observation(
                        field, None, status="missing", detail="not_in_row"
                    )
                else:
                    observations[field] = Observation(field, value, raw=raw)
            return SourceResult(
                status="ok",
                detail=None,
                ref=f"file:{self.path}#L{index}",
                sha256=self._sha,
                fetched_at=self._fetched_at,
                cache="local",
                identity={"marketname": row.get("marketname")},
                observations=observations,
            )
        return SourceResult(
            status="unresolved",
            detail="model_not_found",
            ref=f"file:{self.path}",
            sha256=self._sha,
            fetched_at=self._fetched_at,
            cache="local",
        )

    @staticmethod
    def _lookup(row: Mapping[str, Any], field: str) -> tuple[Any, str | None]:
        """先找扁平点号键，再走嵌套路径；都找不到返回 (None, None)。"""
        if field in row:
            return row[field], field
        node: Any = row
        for part in field.split("."):
            if not isinstance(node, Mapping) or part not in node:
                return None, None
            node = node[part]
        return node, field


class ReconOnlySource(Source):
    """侦察专用源：只量「能不能自动化 + 页面里有没有规格字段」，不进生产采集。"""

    def observe(self, target: ModelTarget, client: HttpClient) -> SourceResult:
        raise NotImplementedError(f"{self.meta.name} 是侦察专用源，不用于生产采集")

    def probe(self, target: ModelTarget, client: HttpClient) -> ProbeOutcome:
        raise NotImplementedError


def _scan_probe_fields(text: str) -> tuple[str, ...]:
    return tuple(
        field for field, pattern in PROBE_PATTERNS.items() if pattern.search(text)
    )


class GsmArenaSource(ReconOnlySource):
    meta = SourceMeta(
        name="gsmarena",
        title="GSMArena 规格页",
        license=GSMARENA_LICENSE,
        homepage="https://www.gsmarena.com/",
        collectable=False,
        notes="搜索页被 Cloudflare Turnstile 挡；自动化不可用（2026-11 实测）。",
    )

    def probe(self, target: ModelTarget, client: HttpClient) -> ProbeOutcome:
        url = "https://www.gsmarena.com/res.php3?sSearch=" + urllib.parse.quote_plus(
            target.model
        )
        fetched = client.fetch(url, source=self.meta.name)
        if not fetched.ok:
            return ProbeOutcome(False, note=fetched.error, ref=fetched.ref)
        blocked = looks_blocked(fetched.text)
        if blocked:
            return ProbeOutcome(
                False,
                note=f"bot_check:{blocked}",
                ref=fetched.ref,
                sha256=fetched.sha256,
            )
        link = re.search(r'href="([a-z0-9_]+-\d+\.php)"', fetched.text)
        if link is None:
            return ProbeOutcome(
                False, note="no_result_link", ref=fetched.ref, sha256=fetched.sha256
            )
        page = client.fetch(
            "https://www.gsmarena.com/" + link.group(1), source=self.meta.name
        )
        if not page.ok:
            return ProbeOutcome(False, note=page.error, ref=page.ref)
        page_text = text_from_html(page.text)
        blocked = looks_blocked(page_text)
        if blocked:
            return ProbeOutcome(
                False, note=f"bot_check:{blocked}", ref=page.ref, sha256=page.sha256
            )
        fields = _scan_probe_fields(page_text)
        return ProbeOutcome(
            bool(fields),
            spec_fields=fields,
            note=None,
            ref=page.ref,
            sha256=page.sha256,
        )


class DeviceSpecificationsSource(ReconOnlySource):
    meta = SourceMeta(
        name="devicespecifications",
        title="DeviceSpecifications 规格页",
        license=DEVICESPECIFICATIONS_LICENSE,
        homepage="https://www.devicespecifications.com/",
        collectable=False,
        notes="搜索页返回 JS 壳（服务端无结果）；自动化不可用（2026-11 实测）。",
    )

    def probe(self, target: ModelTarget, client: HttpClient) -> ProbeOutcome:
        url = (
            "https://www.devicespecifications.com/en/search?q="
            + urllib.parse.quote_plus(target.model)
        )
        fetched = client.fetch(url, source=self.meta.name)
        if not fetched.ok:
            return ProbeOutcome(False, note=fetched.error, ref=fetched.ref)
        blocked = looks_blocked(fetched.text)
        if blocked:
            return ProbeOutcome(
                False,
                note=f"bot_check:{blocked}",
                ref=fetched.ref,
                sha256=fetched.sha256,
            )
        link = re.search(r'href="(/en/model/[^"]+)"', fetched.text)
        if link is None:
            return ProbeOutcome(
                False, note="js_gated_search", ref=fetched.ref, sha256=fetched.sha256
            )
        page = client.fetch(
            "https://www.devicespecifications.com" + link.group(1),
            source=self.meta.name,
        )
        if not page.ok:
            return ProbeOutcome(False, note=page.error, ref=page.ref)
        fields = _scan_probe_fields(text_from_html(page.text))
        return ProbeOutcome(
            bool(fields),
            spec_fields=fields,
            note=None,
            ref=page.ref,
            sha256=page.sha256,
        )


class KimovilSource(ReconOnlySource):
    meta = SourceMeta(
        name="kimovil",
        title="Kimovil 规格页",
        license=KIMOVIL_LICENSE,
        homepage="https://www.kimovil.com/",
        collectable=False,
        notes="Cloudflare 直接 403；自动化不可用（2026-11 实测）。",
    )

    def probe(self, target: ModelTarget, client: HttpClient) -> ProbeOutcome:
        url = "https://www.kimovil.com/en/find-" + urllib.parse.quote_plus(
            target.marketname or target.model
        )
        fetched = client.fetch(url, source=self.meta.name)
        if not fetched.ok:
            return ProbeOutcome(
                False, note=fetched.error, ref=fetched.ref, sha256=fetched.sha256
            )
        blocked = looks_blocked(fetched.text)
        if blocked:
            return ProbeOutcome(
                False,
                note=f"bot_check:{blocked}",
                ref=fetched.ref,
                sha256=fetched.sha256,
            )
        fields = _scan_probe_fields(text_from_html(fetched.text))
        return ProbeOutcome(
            bool(fields), spec_fields=fields, ref=fetched.ref, sha256=fetched.sha256
        )


class WikipediaSource(ReconOnlySource):
    meta = SourceMeta(
        name="wikipedia",
        title="Wikipedia（MediaWiki API）",
        license=WIKIPEDIA_LICENSE,
        homepage="https://en.wikipedia.org/",
        collectable=False,
        notes="许可最干净，但机型条目稀疏、字段不规整；只作交叉核对补充。",
    )

    api = "https://en.wikipedia.org/w/api.php"

    def probe(self, target: ModelTarget, client: HttpClient) -> ProbeOutcome:
        query = urllib.parse.urlencode(
            {
                "action": "query",
                "list": "search",
                "srsearch": f"{target.model} smartphone",
                "srlimit": "1",
                "format": "json",
            }
        )
        search = client.fetch(f"{self.api}?{query}", source=self.meta.name)
        if not search.ok:
            return ProbeOutcome(False, note=search.error, ref=search.ref)
        try:
            hits = json.loads(search.text)["query"]["search"]
        except (ValueError, KeyError, IndexError):
            return ProbeOutcome(False, note="bad_search_json", ref=search.ref)
        if not hits:
            return ProbeOutcome(
                False, note="no_article", ref=search.ref, sha256=search.sha256
            )
        title = str(hits[0].get("title") or "")
        if target.model.casefold() not in title.casefold():
            return ProbeOutcome(
                False, note="no_article_match", ref=search.ref, sha256=search.sha256
            )
        query = urllib.parse.urlencode(
            {
                "action": "query",
                "prop": "extracts",
                "explaintext": "1",
                "titles": title,
                "format": "json",
                "redirects": "1",
            }
        )
        page = client.fetch(f"{self.api}?{query}", source=self.meta.name)
        if not page.ok:
            return ProbeOutcome(False, note=page.error, ref=page.ref)
        try:
            pages = json.loads(page.text)["query"]["pages"]
            extract = str(next(iter(pages.values())).get("extract") or "")
        except (ValueError, KeyError, IndexError):
            return ProbeOutcome(False, note="bad_extract_json", ref=page.ref)
        fields = _scan_probe_fields(extract)
        return ProbeOutcome(
            bool(fields),
            spec_fields=fields,
            note=None,
            ref=page.ref,
            sha256=page.sha256,
        )


class PlayCatalogSource(ReconOnlySource):
    """Google Play 支持设备目录：只有身份（model ↔ marketing name），没有规格。"""

    meta = SourceMeta(
        name="play_catalog",
        title="Google Play supported_devices.csv",
        license=PLAY_CATALOG_LICENSE,
        homepage="https://storage.googleapis.com/play_public/supported_devices.csv",
        collectable=False,
        identity_fields=("identity.brand", "identity.marketname", "identity.device"),
        notes="UTF-16 CSV；给 model → marketing name，可补 identity，规格仍是 0%。",
    )

    url = "https://storage.googleapis.com/play_public/supported_devices.csv"

    def __init__(self) -> None:
        self._index: dict[str, tuple[str, str]] | None = None
        self._error: str | None = None
        self._ref: str | None = None
        self._sha: str | None = None

    def load_index(self, client: HttpClient) -> dict[str, tuple[str, str]] | None:
        if self._index is not None:
            return self._index
        if self._error is not None:
            return None
        fetched = client.fetch(self.url, source=self.meta.name)
        if not fetched.ok or fetched.body is None:
            self._error = fetched.error or "catalog_failed"
            return None
        try:
            text = fetched.body.decode("utf-16")
        except UnicodeDecodeError:
            text = decode_body(fetched.body)
        index: dict[str, tuple[str, str]] = {}
        for line in text.splitlines()[1:]:
            parts = [part.strip().strip('"') for part in line.split(",")]
            if len(parts) < 4:
                continue
            brand, marketing, _device, model = parts[0], parts[1], parts[2], parts[3]
            if model:
                index.setdefault(model.casefold(), (brand, marketing))
        self._index = index
        self._ref = fetched.ref
        self._sha = fetched.sha256
        return index

    def probe(self, target: ModelTarget, client: HttpClient) -> ProbeOutcome:
        index = self.load_index(client)
        if index is None:
            return ProbeOutcome(False, note=self._error, ref=self.url)
        hit = index.get(target.model.casefold())
        return ProbeOutcome(
            False,
            spec_fields=(),
            identity=hit is not None,
            note=None if hit else "model_not_in_catalog",
            ref=self._ref,
            sha256=self._sha,
        )


#: 源名 → 工厂；统一接受 device_faker_ref 关键字（其余源忽略它）。
SOURCE_CATALOGUE: Mapping[str, Callable[..., Source]] = {
    "phonedb": lambda **_: PhoneDbSource(),
    "device_faker_config": lambda **kwargs: DeviceFakerConfigSource(
        ref=kwargs.get("device_faker_ref", DEVICE_FAKER_REF)
    ),
    "gsmarena": lambda **_: GsmArenaSource(),
    "devicespecifications": lambda **_: DeviceSpecificationsSource(),
    "kimovil": lambda **_: KimovilSource(),
    "wikipedia": lambda **_: WikipediaSource(),
    "play_catalog": lambda **_: PlayCatalogSource(),
}


def build_sources(
    names: Sequence[str],
    *,
    local_files: Sequence[str] = (),
    local_license: str = LOCAL_LICENSE,
    device_faker_ref: str = DEVICE_FAKER_REF,
) -> list[Source]:
    """按 --sources 组装适配器；未知名字抛 ValueError（CLI 转成 exit 2）。"""
    sources: list[Source] = []
    for name in names:
        factory = SOURCE_CATALOGUE.get(name)
        if factory is None:
            raise ValueError(f"未知源: {name!r}（可选 {sorted(SOURCE_CATALOGUE)}）")
        sources.append(factory(device_faker_ref=device_faker_ref))
    for path in local_files:
        sources.append(
            LocalJsonlSource(
                path, name=f"local:{Path(path).stem}", license=local_license
            )
        )
    return sources


# ---------------------------------------------------------------------------
# 证据行
# ---------------------------------------------------------------------------


def build_rows(
    target: ModelTarget,
    result: SourceResult,
    *,
    source: SourceMeta,
) -> list[dict[str, Any]]:
    """把一个 (机型, 源) 的结果拆成逐字段证据行 + 一条 __source__ 汇总行。"""
    # dry-run 的取数结果是「本来会去取」，不是取失败：标成 planned 免得被误读成错误。
    status = "planned" if result.cache == "dry_run" else result.status
    base: dict[str, Any] = {
        "schema": EVIDENCE_SCHEMA,
        "id": target.id,
        "platform": target.platform,
        "manufacturer": target.manufacturer,
        "model": target.model,
        "marketname": target.marketname,
        "source": source.name,
        "license": source.license,
        "evidence_level": EVIDENCE_LEVEL,
        "status": status,
        "detail": result.detail,
        "ref": result.ref,
        "sha256": result.sha256,
        "fetched_at": result.fetched_at,
        "cache": result.cache,
    }
    rows: list[dict[str, Any]] = [
        {
            **base,
            "field": SOURCE_FIELD,
            "value": None,
            "raw": None,
            "identity": result.identity or None,
        }
    ]
    if status not in ("ok", "planned"):
        return rows
    for field in SPEC_FIELDS:
        observation = result.observations.get(field)
        rows.append(
            {
                **base,
                "status": observation.status if observation else "missing",
                "detail": observation.detail if observation else "field_absent",
                "field": field,
                "value": observation.value if observation else None,
                "raw": observation.raw if observation else None,
            }
        )
    return rows


def row_key(row: Mapping[str, Any]) -> str:
    """证据行的幂等键：同一天重跑不会写重复行（append-only 文件靠它去重）。"""
    payload = json.dumps(
        [
            row.get("id"),
            row.get("field"),
            row.get("source"),
            row.get("value"),
            row.get("status"),
            row.get("sha256"),
        ],
        ensure_ascii=False,
        sort_keys=True,
    )
    return sha256_bytes(payload.encode())


def resolve_conflicts(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """同 (机型, 字段) 出现不同规范值 → 补一条 conflict 行 + 一条人工队列条目。

    返回 (追加的 conflict 行, 队列条目)；不改动任何已有行，也不删候选。
    """
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        field = str(row.get("field") or "")
        if (
            field == SOURCE_FIELD
            or row.get("status") != "ok"
            or row.get("value") is None
        ):
            continue
        grouped[(str(row.get("id")), field)].append(row)
    conflict_rows: list[dict[str, Any]] = []
    queue: list[dict[str, Any]] = []
    for (device_id, field), candidates in sorted(grouped.items()):
        keys = {canonical_compare_key(field, row["value"]) for row in candidates}
        if len(keys) <= 1:
            continue
        payload = [
            {
                "source": row["source"],
                "value": row["value"],
                "ref": row.get("ref"),
                "sha256": row.get("sha256"),
                "fetched_at": row.get("fetched_at"),
            }
            for row in sorted(candidates, key=lambda item: str(item["source"]))
        ]
        digest = sha256_bytes(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
        )
        first = candidates[0]
        conflict_row = {
            "schema": EVIDENCE_SCHEMA,
            "id": device_id,
            "platform": first.get("platform"),
            "manufacturer": first.get("manufacturer"),
            "model": first.get("model"),
            "marketname": first.get("marketname"),
            "field": field,
            "value": None,
            "raw": None,
            "source": "collector",
            "license": "n/a",
            "evidence_level": "conflict",
            "status": "conflict",
            "detail": f"{len(candidates)} sources disagree",
            "ref": f"conflict:{device_id}:{field}",
            "sha256": digest,
            "fetched_at": now_iso(),
            "cache": None,
            "candidates": payload,
        }
        conflict_rows.append(conflict_row)
        queue.append(
            {
                "id": device_id,
                "field": field,
                "model": first.get("model"),
                "created_at": conflict_row["fetched_at"],
                "resolution": "pending",
                "candidates": payload,
                "evidence_sha256": digest,
            }
        )
    return conflict_rows, queue


def append_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> tuple[int, int]:
    """append-only 追加：已存在的行按幂等键跳过，返回 (写入数, 跳过数)。"""
    existing: set[str] = set()
    if path.is_file():
        for row in read_jsonl(path):
            existing.add(row_key(row))
    written = 0
    skipped = 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            key = row_key(row)
            if key in existing:
                skipped += 1
                continue
            existing.add(key)
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            written += 1
    return written, skipped


# ---------------------------------------------------------------------------
# 侦察（50 机型 × 各源）
# ---------------------------------------------------------------------------


def sample_targets(
    models: Sequence[str],
    *,
    count: int,
    seed: int,
    marketnames: Mapping[str, str] | None = None,
) -> list[ModelTarget]:
    """确定性抽样：按 seed 从稳定排序后的机型串里取 count 个，再升序回排。

    排序键是机型串本身（不含频率），所以同一份设备库 + 同一个 seed
    永远得到同一批机型；报告里写出 seed，任何人都能复现同一批样本。
    """
    unique = sorted({model for model in models if model})
    rng = random.Random(seed)
    picked = list(unique) if count >= len(unique) else rng.sample(unique, count)
    picked.sort()
    names = marketnames or {}
    return [
        ModelTarget(
            id=f"android:library:{model.casefold()}",
            manufacturer="",
            brand="",
            model=model,
            marketname=names.get(model.casefold()),
        )
        for model in picked
    ]


def marketname_index(client: HttpClient) -> dict[str, str]:
    """用 device_faker_config（MIT）补 model → marketname，供按市场名检索的源使用。"""
    source = DeviceFakerConfigSource()
    bundle = source.load_bundle(client)
    if bundle is None:
        return {}
    index: dict[str, str] = {}
    for body in bundle.values():
        model = str(body.get("model") or "").strip().casefold()
        marketname = str(body.get("marketname") or "").strip()
        if model and marketname:
            index.setdefault(model, marketname)
    return index


def run_recon(
    targets: Sequence[ModelTarget],
    sources: Sequence[Source],
    client: HttpClient,
    *,
    out_json: Path | None,
    seed: int,
) -> dict[str, Any]:
    """逐源逐机型 probe，聚合覆盖率；原始结果落 JSON 供报告引用。"""
    per_source: dict[str, dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    for source in sources:
        stats: dict[str, Any] = {
            "source": source.meta.name,
            "title": source.meta.title,
            "license": source.meta.license,
            "homepage": source.meta.homepage,
            "collectable": source.meta.collectable,
            "notes": source.meta.notes,
            "models": len(targets),
            "identity_hits": 0,
            "resolved": 0,
            "resolved_with_spec": 0,
            "field_hits": {field: 0 for field in PROBE_PATTERNS},
            "notes_hist": Counter(),
        }
        for target in targets:
            try:
                outcome = source.probe(target, client)
            except NotImplementedError:  # pragma: no cover - 适配器没实现
                outcome = ProbeOutcome(False, note="not_implemented")
            records.append(
                {
                    "source": source.meta.name,
                    "model": target.model,
                    "resolved": outcome.resolved,
                    "spec_fields": list(outcome.spec_fields),
                    "identity": outcome.identity,
                    "note": outcome.note,
                    "ref": outcome.ref,
                    "sha256": outcome.sha256,
                }
            )
            stats["resolved"] += int(outcome.resolved)
            stats["identity_hits"] += int(bool(outcome.identity))
            if outcome.spec_fields:
                stats["resolved_with_spec"] += 1
            for field in outcome.spec_fields:
                stats["field_hits"][field] = stats["field_hits"].get(field, 0) + 1
            if outcome.note:
                stats["notes_hist"][outcome.note] += 1
        stats["notes_hist"] = dict(stats["notes_hist"].most_common())
        per_source[source.meta.name] = stats
    payload: dict[str, Any] = {
        "schema": "spec-recon/1",
        "generated_at": now_iso(),
        "seed": seed,
        "sample_size": len(targets),
        "models": [target.model for target in targets],
        "sources": per_source,
        "records": records,
        "client": {
            "requests": len(client.requests),
            "cache_hits": client.cache_hits,
            "errors": client.errors,
            "bytes": client.bytes_downloaded,
        },
    }
    if out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return payload


def render_recon_table(payload: Mapping[str, Any]) -> str:
    """把侦察结果拍成等宽表（人看的；报告正文再写分析与许可结论）。"""
    total = max(1, int(payload.get("sample_size") or 0))
    lines = [
        f"样本 {payload['sample_size']} 机型 · seed={payload['seed']} · {payload['generated_at']}",
        "",
        f"{'source':<22}{'identity':>10}{'resolved':>10}{'w/h':>7}{'ppi':>6}{'soc':>6}{'gpu':>6}",
    ]
    for name, stats in (payload.get("sources") or {}).items():
        fields = stats.get("field_hits") or {}

        def pct(key: str, fields: Mapping[str, Any] = fields) -> str:
            return f"{100.0 * int(fields.get(key, 0)) / total:.0f}%"

        lines.append(
            f"{name:<22}{stats['identity_hits']:>10}{stats['resolved']:>10}"
            f"{pct('display.physical.width_px'):>7}{pct('display.physical.ppi'):>6}"
            f"{pct('soc.chipset'):>6}{pct('soc.gpu'):>6}"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="机型规格采集器：物理分辨率/密度/SoC/GPU → specs/evidence 证据行",
    )
    parser.add_argument(
        "--models",
        action="append",
        default=None,
        metavar="GLOB",
        help="机型规范文件（可重复，支持通配）；默认 specs/models/*.jsonl",
    )
    parser.add_argument(
        "--sources", default="phonedb,device_faker_config", help="逗号分隔的源名"
    )
    parser.add_argument("--local-source", action="append", default=[], metavar="JSONL")
    parser.add_argument("--local-license", default=LOCAL_LICENSE)
    parser.add_argument("--device-faker-ref", default=DEVICE_FAKER_REF)
    parser.add_argument(
        "--out",
        default=None,
        help="证据文件；默认 specs/evidence/spec_db/<YYYYMMDD>.jsonl",
    )
    parser.add_argument(
        "--queue",
        default=None,
        help="冲突队列；默认与证据同目录 conflicts-<YYYYMMDD>.jsonl",
    )
    parser.add_argument(
        "--cache-dir",
        default=None,
        help="缓存目录；默认 <specs>/evidence/spec_db/cache",
    )
    parser.add_argument("--cache-ttl", type=float, default=7 * 24 * 3600.0)
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument(
        "--rate", type=float, default=1.0, help="每域名每秒请求数（默认 1.0）"
    )
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument(
        "--limit", type=int, default=None, help="只采前 N 个机型（调试用）"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="零网络、零写盘，只打印计划"
    )
    parser.add_argument(
        "--recon", action="store_true", help="侦察模式：只量覆盖率，不写字段证据"
    )
    parser.add_argument("--recon-sample", type=int, default=50)
    parser.add_argument("--recon-seed", type=int, default=20261125)
    parser.add_argument(
        "--sample-from-library",
        default=None,
        metavar="JSON",
        help="侦察抽样来源的设备库（如 js/DeviceDataDecode.json）；不给则用 --models",
    )
    parser.add_argument("--recon-json", default=None, help="侦察原始结果落盘路径")
    parser.add_argument("--specs-root", default=None)
    return parser


def default_out_path(specs_root: Path) -> Path:
    return (
        specs_root
        / "evidence"
        / "spec_db"
        / f"{datetime.now().strftime('%Y%m%d')}.jsonl"
    )


def queue_path_for(out: Path) -> Path:
    return out.with_name(f"conflicts-{out.stem}.jsonl")


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    specs_root = (
        Path(args.specs_root).expanduser() if args.specs_root else default_specs_root()
    )
    if args.recon and args.dry_run:
        print(
            "--recon 需要真实网络；--dry-run 是零网络模式，两者不能同时用",
            file=sys.stderr,
        )
        return 2
    if args.limit is not None and args.limit <= 0:
        print("--limit 必须 > 0", file=sys.stderr)
        return 2

    cache_dir = None
    if not args.no_cache:
        cache_dir = (
            Path(args.cache_dir).expanduser()
            if args.cache_dir
            else specs_root / "evidence" / "spec_db" / "cache"
        )
    client = HttpClient(
        rate_per_sec=args.rate,
        cache=CacheStore(cache_dir, args.cache_ttl),
        dry_run=args.dry_run,
        timeout=args.timeout,
    )

    source_names = [name.strip() for name in args.sources.split(",") if name.strip()]
    if args.recon:
        for extra in (
            "gsmarena",
            "devicespecifications",
            "kimovil",
            "wikipedia",
            "play_catalog",
        ):
            if extra not in source_names:
                source_names.append(extra)
    try:
        sources = build_sources(
            source_names,
            local_files=args.local_source,
            local_license=args.local_license,
            device_faker_ref=args.device_faker_ref,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    unavailable = [
        source.meta.name for source in sources if not source.meta.collectable
    ]
    if unavailable and not args.recon:
        print(
            f"这些源只用于侦察、不能进生产采集：{unavailable}（用 --recon 测量）",
            file=sys.stderr,
        )
        return 2

    if args.recon:
        if args.sample_from_library:
            models = models_from_library(args.sample_from_library)
            targets = sample_targets(
                models,
                count=args.recon_sample,
                seed=args.recon_seed,
                marketnames=marketname_index(client),
            )
            if not targets:
                print("设备库里没有抽到任何机型", file=sys.stderr)
                return 2
        else:
            patterns = args.models or [str(specs_root / "models" / "*.jsonl")]
            targets, _skipped = load_targets(patterns)
            targets = targets[: args.recon_sample]
            if not targets:
                print(
                    "--recon 没有可采样的机型（给 --sample-from-library 或 --models）",
                    file=sys.stderr,
                )
                return 2
        out_json = (
            Path(args.recon_json).expanduser()
            if args.recon_json
            else specs_root
            / "evidence"
            / "spec_db"
            / f"{datetime.now().strftime('%Y%m%d')}.recon.json"
        )
        payload = run_recon(
            targets, sources, client, out_json=out_json, seed=args.recon_seed
        )
        print(render_recon_table(payload))
        print(f"\n原始结果: {out_json}")
        print(
            f"请求 {len(client.requests)} 次 · 缓存命中 {client.cache_hits} · "
            f"错误 {client.errors} · 下载 {client.bytes_downloaded} 字节"
        )
        return 0

    patterns = args.models or [str(specs_root / "models" / "*.jsonl")]
    targets, skipped = load_targets(patterns)
    for reason in skipped:
        print(f"跳过 {reason}", file=sys.stderr)
    if not targets:
        print(
            f"没有从 {patterns} 读到任何 Android 机型（identity.model 为空？）",
            file=sys.stderr,
        )
        return 2
    if args.limit is not None:
        targets = targets[: args.limit]

    out_path = Path(args.out).expanduser() if args.out else default_out_path(specs_root)
    queue_path = (
        Path(args.queue).expanduser() if args.queue else queue_path_for(out_path)
    )

    rows: list[dict[str, Any]] = []
    status_counter: Counter[str] = Counter()
    for target in targets:
        for source in sources:
            result = source.observe(target, client)
            status_counter[f"{source.meta.name}:{result.status}"] += 1
            rows.extend(build_rows(target, result, source=source.meta))

    conflict_rows, queue = resolve_conflicts(rows)

    if args.dry_run:
        print(
            f"[dry-run] 机型 {len(targets)} × 源 {len(sources)} → 计划写入 {len(rows)} 行证据"
        )
        for row in rows[:20]:
            print(
                f"  {row['id']} {row['field']} = {row['value']!r} "
                f"({row['source']}, {row['status']}, {row['cache']})"
            )
        if len(rows) > 20:
            print(f"  … 其余 {len(rows) - 20} 行省略")
        if conflict_rows:
            print(f"  冲突 {len(conflict_rows)} 条将进队列 {queue_path}")
        if client.planned:
            print(f"[dry-run] 未命中缓存、本应请求 {len(client.planned)} 个 URL：")
            for url in client.planned[:20]:
                print(f"  {url}")
            if len(client.planned) > 20:
                print(f"  … 其余 {len(client.planned) - 20} 个省略")
        print(f"[dry-run] 目标文件（未创建）: {out_path}")
        if skipped:
            print(f"[dry-run] 跳过 {len(skipped)} 行（iOS / 无 model）")
        return 0

    try:
        written, duplicates = append_jsonl(out_path, [*rows, *conflict_rows])
        queue_written = 0
        if queue:
            queue_written, _ = append_jsonl(queue_path, queue)
    except OSError as exc:
        print(f"写盘失败: {exc}", file=sys.stderr)
        return 1
    print(f"证据: {out_path} 写入 {written} 行（重复跳过 {duplicates}）")
    if queue:
        print(f"冲突队列: {queue_path} 新增 {queue_written} 条（{len(queue)} 条冲突）")
    for key, count in sorted(status_counter.items()):
        print(f"  {key}: {count}")
    print(
        f"请求 {len(client.requests)} 次 · 缓存命中 {client.cache_hits} · "
        f"错误 {client.errors} · 下载 {client.bytes_downloaded} 字节"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
