"""预测评估指标（需求文档 6.4 / 原 7.4）。

WAPE 为主精度指标（按销量加权，避免小样本放大）；其余为辅助指标。
阈值本身待 S7 基线复现后回填，本模块不内置任何验收阈值。
"""

import math
from typing import Sequence


def _check(actual: Sequence[float], forecast: Sequence[float]) -> None:
    if len(actual) != len(forecast):
        raise ValueError(
            f"实际值与预测值长度不一致：{len(actual)} vs {len(forecast)}"
        )
    if any(a < 0 for a in actual):
        raise ValueError("销量实际值不得为负")


def wape(actual: Sequence[float], forecast: Sequence[float]) -> float:
    """加权绝对百分比误差 sum|a-f| / sum|a|；分母为 0 时返回 NaN。"""
    _check(actual, forecast)
    denom = sum(abs(a) for a in actual)
    if denom == 0:
        return float("nan")
    return sum(abs(a - f) for a, f in zip(actual, forecast)) / denom


def mape(actual: Sequence[float], forecast: Sequence[float]) -> float:
    """平均绝对百分比误差，跳过实际值为 0 的样本；全为 0 时返回 NaN。"""
    _check(actual, forecast)
    errs = [abs(a - f) / a for a, f in zip(actual, forecast) if a != 0]
    if not errs:
        return float("nan")
    return sum(errs) / len(errs)


def rmse(actual: Sequence[float], forecast: Sequence[float]) -> float:
    """均方根误差；空样本返回 NaN。"""
    _check(actual, forecast)
    if not actual:
        return float("nan")
    return math.sqrt(sum((a - f) ** 2 for a, f in zip(actual, forecast)) / len(actual))


def mae(actual: Sequence[float], forecast: Sequence[float]) -> float:
    """平均绝对误差；空样本返回 NaN。"""
    _check(actual, forecast)
    if not actual:
        return float("nan")
    return sum(abs(a - f) for a, f in zip(actual, forecast)) / len(actual)


def bias(actual: Sequence[float], forecast: Sequence[float]) -> float:
    """系统偏差 sum(f-a)/sum(a)：正值表示整体高估，负值表示低估。"""
    _check(actual, forecast)
    denom = sum(actual)
    if denom == 0:
        return float("nan")
    return sum(f - a for a, f in zip(actual, forecast)) / denom


def interval_coverage(
    actual: Sequence[float],
    lower: Sequence[float],
    upper: Sequence[float],
) -> float:
    """分位数区间覆盖率（如 P10–P90 应接近名义水平 0.8）。"""
    if not (len(actual) == len(lower) == len(upper)):
        raise ValueError("actual / lower / upper 长度必须一致")
    if not actual:
        return float("nan")
    if any(lo > hi for lo, hi in zip(lower, upper)):
        raise ValueError("区间下界不得大于上界")
    hits = sum(1 for a, lo, hi in zip(actual, lower, upper) if lo <= a <= hi)
    return hits / len(actual)


def baseline_improvement(baseline_wape: float, model_wape: float) -> float:
    """基线提升率 (baseline - model) / baseline，正值表示优于基线。"""
    if baseline_wape == 0:
        return float("nan")
    return (baseline_wape - model_wape) / baseline_wape
