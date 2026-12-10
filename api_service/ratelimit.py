"""内存令牌桶限流（token + IP 维度，计划书 7.6 节）。

单 worker 进程内限流，不引第三方依赖：

- 每个 key（`token_id|ip`）维护一个令牌桶，容量 = 每分钟允许次数；
- 桶按"容量 / 窗口秒数"匀速补充，被限流时返回距下次可用的秒数；
- `limit_per_window <= 0` 表示关闭限流（`KUNKUN_API_RATE_LIMIT=0`）；
- 空闲已达上限的桶会被 `prune` 清掉，避免长期运行内存增长。
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

#: 默认限流窗口：1 分钟（计划书 7.6 节 60 次/分钟/token）
DEFAULT_WINDOW_SECONDS: Final[float] = 60.0
#: 默认窗口内容量：60 次（KUNKUN_API_RATE_LIMIT 可覆盖，0 表示关闭）
DEFAULT_LIMIT_PER_WINDOW: Final[int] = 60
#: 429 响应头名（5.1 节）
RETRY_AFTER_HEADER: Final[str] = "Retry-After"


def retry_after_headers(retry_after: float | None) -> dict[str, str]:
    """构造 429 的 `Retry-After` 头（向上取整，最小 1 秒）。"""
    if retry_after is None:
        return {}
    return {RETRY_AFTER_HEADER: str(max(1, int(math.ceil(float(retry_after)))))}


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """一次限流判定的完整结果（便于路由/中间件补充响应头）。"""

    allowed: bool
    retry_after: float | None
    remaining: int
    limit: int
    window_seconds: float
    reset_after: float

    def headers(self) -> dict[str, str]:
        """返回附加响应头：被限流时带 `Retry-After`，并附 `X-RateLimit-*` 观测值。"""
        result = retry_after_headers(self.retry_after)
        result["X-RateLimit-Limit"] = str(self.limit)
        result["X-RateLimit-Remaining"] = str(max(0, self.remaining))
        result["X-RateLimit-Reset"] = str(max(1, int(math.ceil(self.reset_after))))
        return result


def build_limiter(settings: Any) -> TokenBucketLimiter:
    """按 `APISettings` 构造限流器（`KUNKUN_API_RATE_LIMIT` 已在 config 层生效）。

    注意：限流与任务并发（`max_concurrency`/`token_concurrency`）是两套配额，
    互不影响——本函数只读 `rate_limit_per_minute`/`rate_limit_window_seconds`。
    """
    return TokenBucketLimiter(
        limit_per_window=int(getattr(settings, "rate_limit_per_minute", DEFAULT_LIMIT_PER_WINDOW)),
        window_seconds=float(
            getattr(settings, "rate_limit_window_seconds", DEFAULT_WINDOW_SECONDS)
        ),
    )


def build_key(token_id: str | None, ip: str | None) -> str:
    """构造限流 key：同一 token 在不同 IP 独立计数（便于定位共享/泄漏）。"""
    return f"{token_id or 'anonymous'}|{ip or 'unknown'}"


@dataclass(slots=True)
class _Bucket:
    """单个 key 的令牌桶状态。"""

    tokens: float
    updated_at: float


class TokenBucketLimiter:
    """线程安全的内存令牌桶限流器。"""

    def __init__(
        self,
        *,
        limit_per_window: int,
        window_seconds: float = DEFAULT_WINDOW_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.limit_per_window = max(0, int(limit_per_window))
        self.window_seconds = float(window_seconds) if window_seconds > 0 else DEFAULT_WINDOW_SECONDS
        self._clock = clock or time.monotonic
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        """是否开启限流（容量为 0 视为关闭）。"""
        return self.limit_per_window > 0

    @property
    def rate_per_second(self) -> float:
        """令牌补充速率（每秒）。"""
        if not self.enabled:
            return 0.0
        return self.limit_per_window / self.window_seconds

    def _refill(self, bucket: _Bucket, now: float) -> None:
        elapsed = max(0.0, now - bucket.updated_at)
        bucket.tokens = min(
            float(self.limit_per_window), bucket.tokens + elapsed * self.rate_per_second
        )
        bucket.updated_at = now

    def decision(self, key: str) -> RateLimitDecision:
        """尝试消耗一个令牌并返回完整判定（放行/限流 + 剩余量与重试秒数）。"""
        if not self.enabled:
            return RateLimitDecision(
                allowed=True,
                retry_after=None,
                remaining=self.limit_per_window,
                limit=self.limit_per_window,
                window_seconds=self.window_seconds,
                reset_after=self.window_seconds,
            )
        now = self._clock()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = _Bucket(tokens=float(self.limit_per_window), updated_at=now)
                self._buckets[key] = bucket
            self._refill(bucket, now)
            if bucket.tokens >= 1.0:
                bucket.tokens -= 1.0
                return RateLimitDecision(
                    allowed=True,
                    retry_after=None,
                    remaining=int(bucket.tokens),
                    limit=self.limit_per_window,
                    window_seconds=self.window_seconds,
                    reset_after=(self.limit_per_window - bucket.tokens) / self.rate_per_second,
                )
            missing = 1.0 - bucket.tokens
            retry_after = (
                missing / self.rate_per_second if self.rate_per_second else self.window_seconds
            )
            return RateLimitDecision(
                allowed=False,
                retry_after=max(0.001, retry_after),
                remaining=0,
                limit=self.limit_per_window,
                window_seconds=self.window_seconds,
                reset_after=max(0.001, retry_after),
            )

    def check(self, key: str) -> float | None:
        """尝试消耗一个令牌（兼容旧调用）。

        返回：
            None：放行（已扣减令牌）；
            float：被限流，值为建议的 `Retry-After` 秒数。
        """
        result = self.decision(key)
        return None if result.allowed else result.retry_after

    def reset(self, key: str | None = None) -> None:
        """清空指定 key（或全部）的桶；测试与调试使用。"""
        with self._lock:
            if key is None:
                self._buckets.clear()
            else:
                self._buckets.pop(key, None)

    def prune(self) -> int:
        """清理已回满的空闲桶，返回清理数量。"""
        if not self.enabled:
            return 0
        now = self._clock()
        removed = 0
        with self._lock:
            for key in list(self._buckets):
                bucket = self._buckets[key]
                self._refill(bucket, now)
                if bucket.tokens >= float(self.limit_per_window):
                    del self._buckets[key]
                    removed += 1
        return removed

    def snapshot(self) -> dict[str, float]:
        """返回当前各 key 的剩余令牌数（诊断用）。"""
        with self._lock:
            return {key: round(bucket.tokens, 3) for key, bucket in self._buckets.items()}
