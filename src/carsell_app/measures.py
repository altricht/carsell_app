"""销量口径字典与口径隔离校验（需求文档 5.2、FR-02）。

每笔销量事实必须带 measure_type；禁止跨口径直接相加。
口径之间的换算关系由 S1 的《销量口径字典》双签确认后回填，本模块不内置系数。
"""

from typing import Iterable

# S1 定义的六种口径；标签与需求文档 4.3 字段字典一致。
MEASURE_TYPES = frozenset(
    {"wholesale", "retail", "insurance", "delivery", "order", "export"}
)

MEASURE_LABELS = {
    "wholesale": "批发",
    "retail": "零售",
    "insurance": "上险",
    "delivery": "交付",
    "order": "订单",
    "export": "出口",
}


class MeasureError(ValueError):
    """口径相关违规：未知口径或跨口径混加。"""


def validate_measure(measure_type: str) -> str:
    """校验单个口径标识，返回规范化后的值，非法时抛 MeasureError。"""
    if not isinstance(measure_type, str):
        raise MeasureError("measure_type 必须是字符串")
    value = measure_type.strip().lower()
    if value not in MEASURE_TYPES:
        raise MeasureError(
            f"未知口径 {measure_type!r}；合法值：{sorted(MEASURE_TYPES)}"
        )
    return value


def assert_same_measure(items: Iterable[dict]) -> str:
    """校验一批事实记录的口径一致，并返回该口径。

    每条记录需含 measure_type 与 volume。用于在任何汇总/相加之前执行，
    落实「禁止跨口径直接相加」。空集合返回 None。
    """
    found = None
    for i, item in enumerate(items):
        if "measure_type" not in item:
            raise MeasureError(f"第 {i} 条记录缺少 measure_type")
        value = validate_measure(item["measure_type"])
        if found is None:
            found = value
        elif value != found:
            raise MeasureError(
                f"跨口径混加被拒绝：已见 {found!r}，第 {i} 条为 {value!r}；"
                "请先按口径字典换算并标注"
            )
    return found


def sum_volume(items: Iterable[dict]) -> float:
    """在口径校验通过后汇总销量；口径不一致时抛 MeasureError。"""
    items = list(items)
    measure = assert_same_measure(items)
    if measure is None:
        return 0.0
    return sum(float(item["volume"]) for item in items)
