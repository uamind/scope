"""screencast 帧采集与背压（需求文档 §4.4 FR-4.1 / FR-4.3 / FR-4.5，§5.6 / §7.9）。

职责：

1. 在**relay 自己的** CDP 连接上 attach 主标签并 Page.startScreencast（JPEG，
   默认 5fps / 质量 60 / 最大宽 720）；该 session 只属于观测量，绝不发给客户端；
2. 用 Page.screencastFrameAck 的节流实现 5fps 上限（Chrome 收到 ack 才会推下一帧），
   并把帧元数据归一化成 §5.6 的 instance.frame 11 字段；
3. **背压**：帧队列上限 2，只保留最新帧（丢旧不丢新），由 flush() 交给事件总线；
4. **按需暂停**：空闲 idle_pause_seconds 后 Page.stopScreencast，恢复动作时 resume()；
5. **降级**（FR-4.4，P1）：Page.startScreencast 失败时改用 500ms 定时
   Page.captureScreenshot，帧仍是同一套 11 字段（宽高从图片本身解析），
   pause/resume/stop 语义一致，stats() 带 mode/degraded/last_error/fallback_frames；
6. 单帧 8MB 上限（FR-6.6）：超限帧直接丢弃但照样 ack，避免 Chrome 卡死。

本模块不 import websockets / fastapi：client 只需实现
async send(method, params=None, *, session_id=None, timeout=...) 以及
（可选）async close()，测试用假 client 即可覆盖背压路径。
"""

from __future__ import annotations

import asyncio
import base64
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from loguru import logger

__all__ = [
    "DEFAULT_FPS",
    "DEFAULT_MAX_WIDTH",
    "DEFAULT_QUALITY",
    "FALLBACK_INTERVAL_SECONDS",
    "FRAME_BUFFER_SIZE",
    "FRAME_FIELDS",
    "IDLE_PAUSE_SECONDS",
    "MAX_FRAME_BYTES",
    "FrameBuffer",
    "Screencast",
    "ScreencastOptions",
    "frame_payload",
    "image_pixels",
    "screenshot_frame_payload",
]

#: §4.4 FR-4.1 默认参数
DEFAULT_FPS: Final[int] = 5
MIN_FPS: Final[int] = 1
MAX_FPS: Final[int] = 10
DEFAULT_QUALITY: Final[int] = 60
DEFAULT_MAX_WIDTH: Final[int] = 720
#: §4.4 FR-4.3 / §7.9 背压：帧队列最多 2 帧，超出丢旧
FRAME_BUFFER_SIZE: Final[int] = 2
#: 空闲多久暂停 screencast（秒）
IDLE_PAUSE_SECONDS: Final[float] = 5.0
#: §4.4 FR-4.4：startScreencast 失败时的降级帧间隔（定时 Page.captureScreenshot）
FALLBACK_INTERVAL_SECONDS: Final[float] = 0.5
#: §4.6 FR-6.6 单帧上限 8MB
MAX_FRAME_BYTES: Final[int] = 8 * 1024 * 1024
#: instance.frame 固定字段（UI 已按此归一化，不得改名/删减）
FRAME_FIELDS: Final[tuple[str, ...]] = (
    "target_id",
    "format",
    "width",
    "height",
    "device_width",
    "device_height",
    "page_scale_factor",
    "scroll_offset_x",
    "scroll_offset_y",
    "data",
    "at",
)


def _now_rfc() -> str:
    """当前时间（RFC3339，带本地时区偏移，毫秒精度）。"""
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _as_int(value: Any, default: int = 0) -> int:
    """把 CDP 元数据里的数字字段转成 int（非法值用默认值）。"""
    try:
        return round(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    """把 CDP 元数据里的数字字段转成 float（非法值用默认值）。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class ScreencastOptions:
    """帧采集参数（§4.4 FR-4.1；clamp 到合法区间，避免异常值打爆 CPU）。"""

    fps: int = DEFAULT_FPS
    quality: int = DEFAULT_QUALITY
    max_width: int = DEFAULT_MAX_WIDTH
    max_height: int | None = None
    format: str = "jpeg"
    idle_pause_seconds: float | None = IDLE_PAUSE_SECONDS
    #: startScreencast 失败时是否降级为定时 captureScreenshot（§4.4 FR-4.4）
    fallback_enabled: bool = True
    #: 降级帧间隔（秒，默认 500ms）
    fallback_interval: float = FALLBACK_INTERVAL_SECONDS

    def __post_init__(self) -> None:
        object.__setattr__(self, "fps", max(MIN_FPS, min(MAX_FPS, int(self.fps))))
        object.__setattr__(self, "quality", max(10, min(100, int(self.quality))))
        object.__setattr__(self, "max_width", max(160, min(2160, int(self.max_width))))
        if self.max_height is not None:
            object.__setattr__(
                self, "max_height", max(160, min(4096, int(self.max_height)))
            )
        if self.format not in {"jpeg", "png"}:
            object.__setattr__(self, "format", "jpeg")
        object.__setattr__(
            self, "fallback_interval", max(0.05, min(5.0, float(self.fallback_interval)))
        )

    @property
    def interval_seconds(self) -> float:
        """两帧之间的最小间隔（ack 节流用）。"""
        return 1.0 / float(max(MIN_FPS, self.fps))

    def start_params(self, viewport: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Page.startScreencast 参数（最大宽 720，等比算最大高）。"""
        width = self.max_width
        height = self.max_height
        if height is None:
            view = dict(viewport or {})
            view_width = _as_int(view.get("width"))
            view_height = _as_int(view.get("height"))
            if view_width > 0 and view_height > 0:
                height = max(160, min(4096, round(width * view_height / view_width)))
            else:
                height = width
        return {
            "format": self.format,
            "quality": self.quality,
            "maxWidth": width,
            "maxHeight": height,
            "everyNthFrame": 1,
        }


def frame_payload(
    params: Mapping[str, Any],
    *,
    target_id: str | None,
    viewport: Mapping[str, Any] | None = None,
    format: str = "jpeg",
    at: str | None = None,
) -> dict[str, Any]:
    """把 Page.screencastFrame 参数归一化成 instance.frame 的 11 个字段。

    缺 deviceWidth/deviceHeight 时退化为帧尺寸；缺 pageScaleFactor 时退化为 1
    （UI 依赖这些字段做坐标换算，§7.8）。
    """
    metadata = params.get("metadata") or {}
    if not isinstance(metadata, Mapping):
        metadata = {}
    width = _as_int(metadata.get("width"))
    height = _as_int(metadata.get("height"))
    if width <= 0 or height <= 0:
        view = dict(viewport or {})
        width = width or _as_int(view.get("width"))
        height = height or _as_int(view.get("height"))
    device_width = _as_int(metadata.get("deviceWidth"), width) or width
    device_height = _as_int(metadata.get("deviceHeight"), height) or height
    scale = _as_float(metadata.get("pageScaleFactor"), 1.0) or 1.0
    return {
        "target_id": str(target_id or ""),
        "format": str(params.get("format") or format or "jpeg"),
        "width": width,
        "height": height,
        "device_width": device_width,
        "device_height": device_height,
        "page_scale_factor": scale,
        "scroll_offset_x": _as_float(metadata.get("scrollOffsetX")),
        "scroll_offset_y": _as_float(metadata.get("scrollOffsetY")),
        "data": str(params.get("data") or ""),
        "at": at or _now_rfc(),
    }


#: JPEG 里携带尺寸的 SOF 标记（baseline / progressive / lossless / arithmetic）
_JPEG_SOF_MARKERS: Final[frozenset[int]] = frozenset(
    {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
)


def image_pixels(data: bytes | str) -> tuple[int, int]:
    """从 PNG / JPEG 字节（或 base64 文本/字节）里解析 (宽, 高)；失败返回 (0, 0)。

    §4.4 FR-4.4 的降级路径（Page.captureScreenshot）没有 screencastFrame 的
    metadata，尺寸只能从图片本身取；这里只做最小解析，不引入图像库。
    """
    raw = data.encode("ascii", "ignore") if isinstance(data, str) else bytes(data)
    for candidate in _image_candidates(raw):
        size = _parse_image_size(candidate)
        if size[0] > 0 and size[1] > 0:
            return size
    return 0, 0


def _image_candidates(raw: bytes) -> list[bytes]:
    """候选字节：原样 + （不像图片时）base64 解码结果。"""
    candidates = [raw]
    if not (raw[:8] == b"\x89PNG\r\n\x1a\n" or raw[:2] == b"\xff\xd8"):
        try:
            decoded = base64.b64decode(raw, validate=False)
        except Exception:  # noqa: BLE001 - 不是 base64 就只留原样
            decoded = b""
        if decoded:
            candidates.append(decoded)
    return candidates


def _parse_image_size(raw: bytes) -> tuple[int, int]:
    """解析 PNG IHDR / JPEG SOF 的尺寸（不支持返回 (0, 0)）。"""
    if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n" and raw[12:16] == b"IHDR":
        return int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")
    if len(raw) < 4 or raw[:2] != b"\xff\xd8":
        return 0, 0
    index = 2
    size = len(raw)
    while index + 9 <= size:
        if raw[index] != 0xFF:
            index += 1
            continue
        marker = raw[index + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        if marker in (0xD9, 0xDA):
            break
        length = int.from_bytes(raw[index + 2 : index + 4], "big")
        if length < 2:
            break
        if marker in _JPEG_SOF_MARKERS:
            height = int.from_bytes(raw[index + 5 : index + 7], "big")
            width = int.from_bytes(raw[index + 7 : index + 9], "big")
            return width, height
        index += 2 + length - 2
    return 0, 0


def screenshot_frame_payload(
    data: str,
    *,
    target_id: str | None,
    viewport: Mapping[str, Any] | None = None,
    format: str = "jpeg",
    at: str | None = None,
) -> dict[str, Any]:
    """把 Page.captureScreenshot 的结果归一化成 instance.frame 的同一套 11 字段。

    降级路径没有 screencast 元数据：width/height 取图片真实像素，device_width/
    device_height 用设备视口（CSS px）兜底，page_scale_factor 固定 1.0、滚动偏移 0；
    字段名与主路径完全一致，UI 不需要分支（§4.4 FR-4.5）。
    """
    width, height = image_pixels(data)
    view = dict(viewport or {})
    css_width = _as_int(view.get("width"))
    css_height = _as_int(view.get("height"))
    return {
        "target_id": str(target_id or ""),
        "format": str(format or "jpeg"),
        "width": width or css_width,
        "height": height or css_height,
        "device_width": css_width or width,
        "device_height": css_height or height,
        "page_scale_factor": 1.0,
        "scroll_offset_x": 0.0,
        "scroll_offset_y": 0.0,
        "data": str(data or ""),
        "at": at or _now_rfc(),
    }


class FrameBuffer:
    """帧队列（上限 2，只保留最新帧；丢旧不丢新）。"""

    __slots__ = ("_frames", "dropped", "pushed", "size")

    def __init__(self, size: int = FRAME_BUFFER_SIZE) -> None:
        self.size = max(1, int(size))
        self._frames: deque[dict[str, Any]] = deque(maxlen=self.size)
        self.pushed = 0
        self.dropped = 0

    def __len__(self) -> int:
        return len(self._frames)

    def push(self, frame: dict[str, Any]) -> None:
        """入队一帧；队列满时丢最旧（背压）。"""
        self.pushed += 1
        if len(self._frames) >= self.size:
            self.dropped += 1
        self._frames.append(frame)

    def drain(self) -> list[dict[str, Any]]:
        """取出当前所有帧（先进先出）。"""
        frames = list(self._frames)
        self._frames.clear()
        return frames

    def clear(self) -> None:
        """清空队列（不计数丢帧）。"""
        self._frames.clear()


class Screencast:
    """一个实例的帧采集器（Page.startScreencast + ack 节流 + 背压 + 按需暂停）。"""

    def __init__(
        self,
        client: Any,
        *,
        target_id: str | None = None,
        options: ScreencastOptions | None = None,
        viewport: Mapping[str, Any] | None = None,
        on_frame: Callable[[dict[str, Any]], None] | None = None,
        clock: Callable[[], float] | None = None,
        buffer_size: int = FRAME_BUFFER_SIZE,
    ) -> None:
        self._client = client
        self.target_id = str(target_id or "") or None
        self.options = options or ScreencastOptions()
        self.viewport = dict(viewport or {})
        self.on_frame = on_frame
        self._clock = clock or time.monotonic
        self._buffer = FrameBuffer(buffer_size)
        self._wake = asyncio.Event()
        self._pump_task: asyncio.Task | None = None
        self._watchdog_task: asyncio.Task | None = None
        self._fallback_task: asyncio.Task | None = None
        self._last_ack_ts = 0.0
        self._last_activity = self._clock()
        self.session_id: str | None = None
        self.running = False
        self.paused = False
        self.pause_reason = ""
        #: 采集模式：screencast（主路径）/ screenshot（FR-4.4 降级）/ off
        self.mode: str = "off"
        self.frames = 0
        self.fallback_frames = 0
        self.dropped_large = 0
        self.last_frame_at: str | None = None
        self.last_error: str | None = None

    # ------------------------------------------------------------------ 生命周期
    async def start(self, *, target_id: str | None = None) -> bool:
        """attach 主标签并开始推帧；startScreencast 失败时降级为定时截图。

        返回 True 表示「已在采集」（正常 screencast 或降级后的 captureScreenshot）；
        只有连 attach 都失败（没有 session）才返回 False（无法降级）。
        """
        if self.running:
            return True
        tid = str(target_id or self.target_id or "")
        if not tid:
            self.last_error = "缺少主标签 targetId"
            return False
        try:
            attached = await self._client.send(
                "Target.attachToTarget", {"targetId": tid, "flatten": True}, timeout=5.0
            )
            session_id = str((attached or {}).get("sessionId") or "")
            if not session_id:
                self.last_error = "Target.attachToTarget 未返回 sessionId"
                return False
            self.session_id = session_id
            self.target_id = tid
            await self._client.send("Page.enable", {}, session_id=session_id, timeout=5.0)
        except Exception as exc:  # noqa: BLE001 - attach 失败：没有 session，无法降级
            self.session_id = None
            self.last_error = type(exc).__name__ + ": " + str(exc)[:160]
            logger.info("screencast attach 失败（无法降级）: {}", self.last_error)
            return False
        try:
            await self._client.send(
                "Page.startScreencast",
                self.options.start_params(self.viewport),
                session_id=session_id,
                timeout=5.0,
            )
        except Exception as exc:  # noqa: BLE001 - FR-4.4：降级为 500ms 截图
            self.last_error = type(exc).__name__ + ": " + str(exc)[:160]
            if not self.options.fallback_enabled:
                logger.info("screencast 启动失败且未开启降级: {}", self.last_error)
                await self._detach()
                return False
            self.mode = "screenshot"
            logger.warning(
                "screencast 启动失败，降级为定时 captureScreenshot（{}ms）: target={} 原因={}",
                round(self.options.fallback_interval * 1000),
                self.target_id,
                self.last_error,
            )
            return self._start_loops()
        self.mode = "screencast"
        return self._start_loops()

    def _start_loops(self) -> bool:
        """起泵 / 空闲看门狗（以及降级时的截图循环）。"""
        self.running = True
        self.paused = False
        self.pause_reason = ""
        self._last_activity = self._clock()
        self._pump_task = asyncio.create_task(self._pump_loop(), name="instance-screencast")
        if self.options.idle_pause_seconds:
            self._watchdog_task = asyncio.create_task(
                self._watchdog_loop(), name="instance-screencast-idle"
            )
        if self.mode == "screenshot":
            self._fallback_task = asyncio.create_task(
                self._fallback_loop(), name="instance-screencast-fallback"
            )
        logger.info(
            "帧采集已启动: mode={} target_id={} session={} fps={} quality={} max_width={}",
            self.mode,
            self.target_id,
            self.session_id,
            self.options.fps,
            self.options.quality,
            self.options.max_width,
        )
        return True

    async def stop(self) -> None:
        """停止推帧并 detach 观测量 session（幂等）。"""
        was_running = self.running
        mode = self.mode
        self.running = False
        self.paused = False
        self.mode = "off"
        self._cancel(self._pump_task)
        self._cancel(self._watchdog_task)
        self._cancel(self._fallback_task)
        self._pump_task = None
        self._watchdog_task = None
        self._fallback_task = None
        if not was_running or not self.session_id:
            self.session_id = None
            return
        if mode == "screencast":
            try:
                await self._client.send(
                    "Page.stopScreencast", {}, session_id=self.session_id, timeout=2.0
                )
            except Exception as exc:  # noqa: BLE001 - 关闭阶段只记日志
                logger.debug("Page.stopScreencast 失败（忽略）: {}", exc)
        await self._detach()

    async def _detach(self) -> None:
        """detach 观测 session（关闭 / 不可用时的收尾，幂等）。"""
        session_id = self.session_id
        self.session_id = None
        if not session_id:
            return
        try:
            await self._client.send(
                "Target.detachFromTarget", {"sessionId": session_id}, timeout=2.0
            )
        except Exception as exc:  # noqa: BLE001 - 关闭阶段只记日志
            logger.debug("Target.detachFromTarget 失败（忽略）: {}", exc)

    async def pause(self, reason: str = "idle") -> None:
        """暂停推帧；session 保留，resume 时恢复（两种模式都支持）。"""
        if not self.running or self.paused or not self.session_id:
            return
        if self.mode == "screencast":
            try:
                await self._client.send(
                    "Page.stopScreencast", {}, session_id=self.session_id, timeout=3.0
                )
            except Exception as exc:  # noqa: BLE001 - 暂停失败不影响操作
                logger.debug("screencast 暂停失败（忽略）: {}", exc)
        self.paused = True
        self.pause_reason = str(reason or "idle")
        self._buffer.clear()

    async def resume(self) -> None:
        """恢复推帧（动作触发；FR-4.3 要求恢复后 300ms 内出帧）。"""
        if not self.running or not self.paused or not self.session_id:
            return
        if self.mode == "screencast":
            try:
                await self._client.send(
                    "Page.startScreencast",
                    self.options.start_params(self.viewport),
                    session_id=self.session_id,
                    timeout=3.0,
                )
            except Exception as exc:  # noqa: BLE001 - 恢复失败则保持暂停
                logger.debug("screencast 恢复失败（忽略）: {}", exc)
                return
        self.paused = False
        self.pause_reason = ""
        self._last_activity = self._clock()

    def note_activity(self) -> None:
        """记录一次用户动作（空闲暂停计时基准）。"""
        self._last_activity = self._clock()

    # ------------------------------------------------------------------ 帧处理
    async def handle_frame(
        self, params: Mapping[str, Any], *, session_id: str | None = None
    ) -> dict[str, Any] | None:
        """处理一帧：归一化 -> 入队（背压）-> ack（fps 节流）。"""
        if not self.running:
            return None
        if session_id and self.session_id and session_id != self.session_id:
            return None
        frame = frame_payload(
            params,
            target_id=self.target_id,
            viewport=self.viewport,
            format=self.options.format,
        )
        if len(frame["data"]) > MAX_FRAME_BYTES:
            self.dropped_large += 1
            await self._ack(params)
            return None
        self._buffer.push(frame)
        self.frames += 1
        self.last_frame_at = str(frame["at"])
        self.note_activity()
        self._wake.set()
        await self._ack(params)
        return frame

    async def flush(self) -> int:
        """把缓冲里的帧交给 on_frame（事件总线）；返回推送条数。"""
        frames = self._buffer.drain()
        published = 0
        for frame in frames:
            sink = self.on_frame
            if sink is None:
                continue
            try:
                sink(frame)
            except Exception as exc:  # noqa: BLE001 - 事件总线异常不影响采集
                logger.debug("帧推送失败（忽略）: {}: {}", type(exc).__name__, exc)
                continue
            published += 1
        return published

    async def drain(self) -> int:
        """立即把缓冲帧推出去（测试 / 收尾用）。"""
        return await self.flush()

    @property
    def degraded(self) -> bool:
        """是否处于 FR-4.4 的截图降级模式。"""
        return self.mode == "screenshot"

    @property
    def buffered(self) -> int:
        """当前缓冲帧数（背压断言用）。"""
        return len(self._buffer)

    @property
    def dropped(self) -> int:
        """因队列满被丢弃的帧数。"""
        return self._buffer.dropped

    def stats(self) -> dict[str, Any]:
        """screencast 统计（实例详情 / 诊断用）。"""
        return {
            "running": self.running,
            "paused": self.paused,
            "pause_reason": self.pause_reason,
            "target_id": self.target_id,
            "session_id": self.session_id,
            "fps": self.options.fps,
            "quality": self.options.quality,
            "max_width": self.options.max_width,
            "mode": self.mode,
            "degraded": self.degraded,
            "fallback_interval": self.options.fallback_interval,
            "frames": self.frames,
            "fallback_frames": self.fallback_frames,
            "dropped": self._buffer.dropped,
            "dropped_large": self.dropped_large,
            "buffered": len(self._buffer),
            "last_frame_at": self.last_frame_at,
            "last_error": self.last_error,
        }

    # ------------------------------------------------------------------ 降级采集
    async def _fallback_loop(self) -> None:
        """§4.4 FR-4.4：startScreencast 不可用时，按 fallback_interval 定时截图。"""
        interval = max(0.05, float(self.options.fallback_interval))
        try:
            while self.running and self.mode == "screenshot":
                if not self.paused:
                    await self._capture_once()
                await asyncio.sleep(interval)
        except asyncio.CancelledError:  # pragma: no cover - 正常取消
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("截图降级循环退出: {}: {}", type(exc).__name__, exc)

    async def _capture_once(self) -> dict[str, Any] | None:
        """截一帧（base64）并入队；失败只更新 last_error，不打断循环。"""
        session_id = self.session_id
        if not session_id:
            return None
        params: dict[str, Any] = {
            "format": self.options.format,
            "captureBeyondViewport": False,
            "optimizeForSpeed": True,
        }
        if self.options.format == "jpeg":
            params["quality"] = self.options.quality
        try:
            result = await self._client.send(
                "Page.captureScreenshot", params, session_id=session_id, timeout=5.0
            )
        except Exception as exc:  # noqa: BLE001 - 降级失败只记录原因
            self.last_error = type(exc).__name__ + ": " + str(exc)[:160]
            return None
        data = str((result or {}).get("data") or "")
        if not data:
            return None
        if len(data) > MAX_FRAME_BYTES:
            self.dropped_large += 1
            return None
        frame = screenshot_frame_payload(
            data,
            target_id=self.target_id,
            viewport=self.viewport,
            format=self.options.format,
        )
        self._buffer.push(frame)
        self.frames += 1
        self.fallback_frames += 1
        self.last_frame_at = str(frame["at"])
        self.note_activity()
        self._wake.set()
        return frame

    # ------------------------------------------------------------------ 内部
    async def _ack(self, params: Mapping[str, Any]) -> None:
        """按 fps 节流回 screencastFrameAck（Chrome 收到 ack 才推下一帧）。"""
        frame_session = params.get("sessionId")
        if frame_session is None or not self.session_id:
            return
        interval = self.options.interval_seconds
        delay = interval - (self._clock() - self._last_ack_ts)
        if delay > 0:
            await asyncio.sleep(min(delay, interval))
        try:
            await self._client.send(
                "Page.screencastFrameAck",
                {"sessionId": frame_session},
                session_id=self.session_id,
                timeout=2.0,
            )
        except Exception as exc:  # noqa: BLE001 - ack 失败只会让 Chrome 停帧
            logger.debug("screencastFrameAck 失败（忽略）: {}", exc)
            return
        self._last_ack_ts = self._clock()

    async def _pump_loop(self) -> None:
        """后台泵：有帧就推给事件总线（推的是「最新 N 帧」，不是每一帧）。"""
        try:
            while self.running:
                await self._wake.wait()
                self._wake.clear()
                await self.flush()
        except asyncio.CancelledError:  # pragma: no cover - 正常取消
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("screencast 泵退出: {}: {}", type(exc).__name__, exc)

    async def _watchdog_loop(self) -> None:
        """空闲暂停看门狗（FR-4.3：空闲 5s 后暂停，CPU 回落）。"""
        idle = float(self.options.idle_pause_seconds or 0.0)
        if idle <= 0:
            return
        tick = min(1.0, idle)
        try:
            while self.running:
                await asyncio.sleep(tick)
                if not self.running or self.paused:
                    continue
                if (self._clock() - self._last_activity) >= idle:
                    await self.pause(reason="idle")
        except asyncio.CancelledError:  # pragma: no cover - 正常取消
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("screencast 空闲看门狗退出: {}", exc)

    @staticmethod
    def _cancel(task: asyncio.Task | None) -> None:
        """取消后台任务（幂等）。"""
        if task is None or task.done():
            return
        task.cancel()
