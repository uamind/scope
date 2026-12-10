from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from libs.captcha_solver import Point


@dataclass(frozen=True)
class OrderedCaptchaClick:
    """单个验证码点选坐标及其题面顺序信息。"""

    point: Point  # 运行期为 libs.captcha_solver.Point；仅类型检查期导入避免循环导入
    label: str
    order: int | None
    original_index: int


def order_click_points(
    points: Sequence[Point] | None,
    labels: Sequence[str | None] | None = None,
    orders: Sequence[int | None] | None = None,
) -> list[OrderedCaptchaClick]:
    """按题面顺序对验证码点选坐标排序。

    - points: list[Point]（必填）
    - labels: list[str] | None，与 points 同序，缺失补 ""
    - orders: list[int|None] | None，与 points 同序，缺失补 None

    规则：当且仅当所有点都有有效 int order 时，按 (order, original_index) 升序
    稳定排序；否则保留识别原始顺序（安全回退）。任何异常都吞掉并回退到原始顺序，
    保证永不抛出。
    """
    try:
        point_list = list(points or [])

        label_list = list(labels) if labels is not None else []
        order_list = list(orders) if orders is not None else []

        ordered: list[OrderedCaptchaClick] = []
        for index, point in enumerate(point_list):
            label = label_list[index] if index < len(label_list) else ""
            label = str(label) if label is not None else ""

            order_value = order_list[index] if index < len(order_list) else None
            if not isinstance(order_value, int) or isinstance(order_value, bool):
                order_value = None

            ordered.append(
                OrderedCaptchaClick(
                    point=point,
                    label=label,
                    order=order_value,
                    original_index=index,
                )
            )

        # 仅当全部坐标都带有有效 int order 时才按 order 升序稳定排序；
        # 否则保留识别原始顺序，避免部分有序导致点击错乱。
        all_ordered = bool(ordered) and all(item.order is not None for item in ordered)
        if all_ordered:
            ordered.sort(key=lambda item: (item.order, item.original_index))

        return ordered
    except Exception:  # noqa: BLE001 - 排序为尽力而为，任何异常都回退到原始顺序，绝不抛出
        fallback: list[OrderedCaptchaClick] = []
        try:
            for index, point in enumerate(list(points or [])):
                fallback.append(
                    OrderedCaptchaClick(
                        point=point,
                        label="",
                        order=None,
                        original_index=index,
                    )
                )
        except Exception:  # noqa: BLE001 - 连原始顺序都无法构造时返回空列表
            return []
        return fallback
