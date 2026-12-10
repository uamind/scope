from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable


@dataclass
class VisionKeyLease:
    key: str
    index: int
    redacted: str


@dataclass
class _KeyState:
    key: str
    minute_bucket: int = -1
    minute_count: int = 0
    total_count: int = 0
    last_used_at: float = 0.0
    cooldown_until: float = 0.0
    fail_count: int = 0


class VisionApiKeyPool:
    """Thread-safe API key pool with fair per-minute distribution."""

    def __init__(self, clock: Callable[[], float] | None = None):
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._fingerprint: tuple[str, ...] = ()
        self._states: list[_KeyState] = []

    def acquire(
        self,
        keys: Iterable[str],
        *,
        total_rpm: int = 2000,
        cooldown_seconds: int = 60,
    ) -> VisionKeyLease:
        key_list = _dedupe_keys(keys)
        if not key_list:
            raise RuntimeError("视觉AI请求失败：未配置可用 API Key")
        total_rpm = max(1, int(total_rpm or 1))
        cooldown_seconds = max(1, int(cooldown_seconds or 1))
        per_key_rpm = max(1, total_rpm // len(key_list))
        now = self._clock()
        minute_bucket = int(now // 60)
        with self._lock:
            self._sync_states(key_list)
            for state in self._states:
                if state.minute_bucket != minute_bucket:
                    state.minute_bucket = minute_bucket
                    state.minute_count = 0
            candidates = [
                (index, state)
                for index, state in enumerate(self._states)
                if state.cooldown_until <= now and state.minute_count < per_key_rpm
            ]
            if not candidates:
                cooldown_candidates = [
                    (index, state)
                    for index, state in enumerate(self._states)
                    if state.cooldown_until <= now
                ]
                candidates = cooldown_candidates or list(enumerate(self._states))
            index, state = min(
                candidates,
                key=lambda item: (
                    item[1].minute_count,
                    item[1].total_count,
                    item[1].last_used_at,
                    item[0],
                ),
            )
            state.minute_count += 1
            state.total_count += 1
            state.last_used_at = now
            if state.cooldown_until <= now:
                state.cooldown_until = 0.0
            return VisionKeyLease(state.key, index, _redact_key(state.key))

    def mark_success(self, lease: VisionKeyLease) -> None:
        with self._lock:
            state = self._state_for_lease(lease)
            if state is None:
                return
            state.fail_count = 0
            state.cooldown_until = 0.0

    def mark_failure(
        self,
        lease: VisionKeyLease,
        *,
        cooldown_seconds: int = 60,
        penalty_seconds: int | None = None,
    ) -> None:
        cooldown_seconds = max(1, int(cooldown_seconds or 1))
        penalty_seconds = (
            cooldown_seconds if penalty_seconds is None else max(1, penalty_seconds)
        )
        now = self._clock()
        with self._lock:
            state = self._state_for_lease(lease)
            if state is None:
                return
            state.fail_count += 1
            state.cooldown_until = max(state.cooldown_until, now + penalty_seconds)

    def snapshot(self) -> list[dict[str, object]]:
        with self._lock:
            return [
                {
                    "index": index,
                    "key": _redact_key(state.key),
                    "minute_count": state.minute_count,
                    "total_count": state.total_count,
                    "cooldown_until": state.cooldown_until,
                    "fail_count": state.fail_count,
                }
                for index, state in enumerate(self._states)
            ]

    def reset(self) -> None:
        with self._lock:
            self._fingerprint = ()
            self._states = []

    def _sync_states(self, keys: list[str]) -> None:
        fingerprint = tuple(keys)
        if fingerprint == self._fingerprint:
            return
        old = {state.key: state for state in self._states}
        self._states = [old.get(key, _KeyState(key=key)) for key in keys]
        self._fingerprint = fingerprint

    def _state_for_lease(self, lease: VisionKeyLease) -> _KeyState | None:
        if 0 <= lease.index < len(self._states):
            state = self._states[lease.index]
            if state.key == lease.key:
                return state
        for state in self._states:
            if state.key == lease.key:
                return state
        return None


def parse_vision_api_keys(value: object = None) -> tuple[str, ...]:
    """Parse configurable key pool from explicit value or environment."""
    raw = value
    if raw is None or str(raw).strip() == "":
        try:
            from config.configs import VISION_API_KEYS
        except ImportError:  # pragma: no cover
            VISION_API_KEYS = ""
        raw = VISION_API_KEYS
    if raw is None or str(raw).strip() == "":
        raw = os.environ.get("YXAI_API_KEYS") or os.environ.get("VISION_API_KEYS")
    if raw is None or str(raw).strip() == "":
        raw = (
            os.environ.get("YXAI_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
            or os.environ.get("ANTHROPIC_API_KEY")
        )
    if raw is None:
        return ()
    if isinstance(raw, (list, tuple, set)):
        return tuple(_dedupe_keys(str(item).strip() for item in raw))
    return tuple(_dedupe_keys(re.split(r"[\s,;]+", str(raw).strip())))


def _dedupe_keys(keys: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for key in keys:
        key = str(key or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(key)
    return result


def _redact_key(key: str) -> str:
    key = str(key or "")
    if len(key) <= 8:
        return "***"
    return f"{key[:4]}...{key[-4:]}"
