"""无头执行内核导入期副作用测试（计划书 §2.2 C4）。

覆盖点：
1. 无显示器（get_monitors 抛异常、QT_QPA_PLATFORM 未设置）时仍能 import libs.KunScan，
   屏幕分区回退 (1, 1)、窗口槽位回退 1 个，均不抛异常。
2. 屏幕可用时分区数与窗口坐标与原算法逐值一致（1920x1080 / 2560x1440 / 3840x2160 三组 mock）。
3. import 期不探测显示器、不创建 QApplication（在全新解释器中断言，避免被其它用例预置状态干扰）。
"""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import libs.KunScan as kunscan

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PARTITION_WIDTH = 500
DEFAULT_PARTITION_HEIGHT = 500


def _legacy_partitions(screen_width: int, screen_height: int) -> tuple[int, int]:
    """复刻惰性化之前的旧算法，用于逐值对比分区数与窗口坐标。"""
    num_partitions_x = screen_width // DEFAULT_PARTITION_WIDTH + (
        1 if screen_width % DEFAULT_PARTITION_WIDTH > 400 else 0
    )
    num_partitions_y = screen_height // DEFAULT_PARTITION_HEIGHT + (
        1 if screen_height % DEFAULT_PARTITION_HEIGHT > 400 else 0
    )
    return num_partitions_x, num_partitions_y


def _legacy_coordinates(partition_number: int, partitions_x: int) -> tuple[int, int]:
    """复刻旧算法的窗口坐标换算。"""
    return (
        (partition_number % partitions_x) * DEFAULT_PARTITION_WIDTH,
        (partition_number // partitions_x) * DEFAULT_PARTITION_HEIGHT,
    )


class _FakeMonitor:
    """最小显示器桩，仅提供分区计算用到的宽高。"""

    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height


def _patch_monitors(monkeypatch: pytest.MonkeyPatch, monitors: list[_FakeMonitor] | Exception) -> None:
    """把 KunScan 里的 get_monitors 换成测试桩，可返回 mock 显示器或直接抛异常。"""

    def _fake_get_monitors() -> list[_FakeMonitor]:
        if isinstance(monitors, Exception):
            raise monitors
        return monitors

    monkeypatch.setattr(kunscan, "get_monitors", _fake_get_monitors)


@pytest.fixture
def clean_screen_cache():
    """每个用例前后清空屏幕分区/槽位缓存，避免用例之间相互影响。"""
    kunscan.reset_screen_caches()
    yield
    kunscan.reset_screen_caches()


def _run_isolated(code: str) -> subprocess.CompletedProcess[str]:
    """在全新解释器中执行代码：移除 QT_QPA_PLATFORM 与 DISPLAY，模拟无显示器机器。"""
    env = os.environ.copy()
    env.pop("QT_QPA_PLATFORM", None)
    env.pop("DISPLAY", None)
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


def test_screen_probe_failure_falls_back_to_single_partition(
    monkeypatch: pytest.MonkeyPatch, clean_screen_cache
) -> None:
    """屏幕探测抛异常时分区回退 (1, 1)、槽位回退 1 个，不向上抛异常。"""
    _patch_monitors(monkeypatch, RuntimeError("no display available"))

    assert kunscan.get_screen_partitions() == (1, 1)
    assert kunscan.get_screen_slots() == [False]
    assert kunscan.get_partition_coordinates(0) == (0, 0)


@pytest.mark.parametrize(
    ("screen_width", "screen_height"),
    [(1920, 1080), (2560, 1440), (3840, 2160)],
)
def test_partitions_and_coordinates_match_legacy_algorithm(
    monkeypatch: pytest.MonkeyPatch,
    clean_screen_cache,
    screen_width: int,
    screen_height: int,
) -> None:
    """屏幕可用时分区数与窗口坐标和旧算法逐值一致。"""
    _patch_monitors(monkeypatch, [_FakeMonitor(screen_width, screen_height)])
    expected_partitions = _legacy_partitions(screen_width, screen_height)

    assert kunscan.calculate_partitions() == expected_partitions
    assert kunscan.get_screen_partitions() == expected_partitions

    slots = kunscan.get_screen_slots()
    expected_slot_count = expected_partitions[0] * expected_partitions[1] - 1
    assert len(slots) == expected_slot_count
    assert all(slot is False for slot in slots)

    for partition_number in range(expected_slot_count):
        assert kunscan.get_partition_coordinates(partition_number) == _legacy_coordinates(
            partition_number, expected_partitions[0]
        )


def test_screen_partitions_and_slots_are_cached(
    monkeypatch: pytest.MonkeyPatch, clean_screen_cache
) -> None:
    """分区与槽位首次调用后缓存：重复取用不再探测显示器，且返回同一份对象。"""
    calls: list[int] = []

    def _counting_get_monitors() -> list[_FakeMonitor]:
        calls.append(len(calls))
        return [_FakeMonitor(1920, 1080)]

    monkeypatch.setattr(kunscan, "get_monitors", _counting_get_monitors)

    first_partitions = kunscan.get_screen_partitions()
    first_slots = kunscan.get_screen_slots()
    assert kunscan.get_screen_partitions() is first_partitions
    assert kunscan.get_screen_slots() is first_slots
    assert calls == [0]

    kunscan.reset_screen_caches()
    assert kunscan.get_screen_slots() is not first_slots
    assert calls == [0, 1]


def test_import_without_display_succeeds_and_falls_back_to_single_slot() -> None:
    """无显示器且未设置 QT_QPA_PLATFORM 时，import libs.KunScan 成功并回退单槽位。"""
    result = _run_isolated(
        """
        import os

        import screeninfo

        assert 'QT_QPA_PLATFORM' not in os.environ, '子进程应模拟无显示器环境'

        def _no_display():
            raise RuntimeError("no display available")

        screeninfo.get_monitors = _no_display

        from PySide6.QtWidgets import QApplication

        import libs.KunScan as kunscan

        assert QApplication.instance() is None, 'import 期不应创建 QApplication'
        assert kunscan.get_screen_partitions() == (1, 1)
        assert kunscan.get_screen_slots() == [False]
        print('OK')
        """
    )
    assert result.returncode == 0, result.stderr
    assert 'OK' in result.stdout


def test_import_does_not_probe_monitors_and_does_not_create_qapplication() -> None:
    """import 期不调用 get_monitors、不创建 QApplication；首次取分区时才探测一次。"""
    result = _run_isolated(
        """
        import os

        import screeninfo

        assert 'QT_QPA_PLATFORM' not in os.environ, '子进程不应预置 offscreen 平台'

        calls = []

        class FakeMonitor:
            def __init__(self, width, height):
                self.width = width
                self.height = height

        def _counting_get_monitors():
            calls.append(1)
            return [FakeMonitor(1920, 1080)]

        screeninfo.get_monitors = _counting_get_monitors

        from PySide6.QtWidgets import QApplication

        import libs.KunScan as kunscan

        assert QApplication.instance() is None, 'import 期不应创建 QApplication'
        assert calls == [], 'import 期不应探测显示器，实际调用 %d 次' % len(calls)
        assert kunscan.get_screen_partitions() == (4, 2)
        assert len(kunscan.get_screen_slots()) == 7
        assert len(calls) == 1, '首次取分区应只探测一次，实际 %d 次' % len(calls)
        print('OK')
        """
    )
    assert result.returncode == 0, result.stderr
    assert 'OK' in result.stdout


def test_first_free_slot_and_release_match_original_window_behaviour(
    monkeypatch: pytest.MonkeyPatch, clean_screen_cache
) -> None:
    """模拟 changeAndStart 的窗口分配：首个空闲槽位取用、任务结束释放后下轮复用。"""
    _patch_monitors(monkeypatch, [_FakeMonitor(1920, 1080)])
    slots = kunscan.get_screen_slots()

    def _allocate() -> tuple[int | None, tuple[int, int]]:
        # 与 changeAndStart 原逻辑一致：从左到右找第一个空闲槽位并标记占用
        for index, busy in enumerate(slots):
            if not busy:
                slots[index] = True
                return index, kunscan.get_partition_coordinates(index)
        return None, (0, 0)

    assert _allocate() == (0, (0, 0))
    assert _allocate() == (1, (500, 0))

    slots[0] = False
    assert _allocate() == (0, (0, 0))

