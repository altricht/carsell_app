"""基线模型与滚动原点回测切分（需求文档 6.3 基线层、6.5 回测方案）。

严格防止未来信息泄漏：切分只使用截止点之前的历史；禁止随机切分。
"""

from typing import Iterator, Sequence, Tuple


def moving_average(history: Sequence[float], window: int = 3) -> float:
    """移动平均基线：最近 window 期的均值，作为下一期点预测。"""
    if window < 1:
        raise ValueError("window 必须 >= 1")
    if not history:
        raise ValueError("history 不能为空")
    if window > len(history):
        raise ValueError("window 不得超过历史长度")
    tail = history[-window:]
    if any(v < 0 for v in tail):
        raise ValueError("销量历史值不得为负")
    return sum(tail) / window


def seasonal_naive(history: Sequence[float], period: int = 12) -> float:
    """同期比基线：取上一周期同位置的值，作为下一期点预测。"""
    if period < 1:
        raise ValueError("period 必须 >= 1")
    if len(history) < period:
        raise ValueError("历史长度不足一个周期，无法使用同期比")
    value = history[-period]
    if value < 0:
        raise ValueError("销量历史值不得为负")
    return value


def rolling_origin_splits(
    series: Sequence[float],
    min_train: int,
    horizon: int,
    step: int = 1,
) -> Iterator[Tuple[list, list]]:
    """生成滚动原点 (train, test) 切分，禁止随机切分。

    train 恒为 series[:origin]，test 恒为 series[origin:origin+horizon]；
    最后一个切分保证 test 长度为 horizon（不足则停止），不会泄漏未来信息。
    """
    if min_train < 1 or horizon < 1 or step < 1:
        raise ValueError("min_train / horizon / step 必须 >= 1")
    if len(series) < min_train + horizon:
        return
    origin = min_train
    while origin + horizon <= len(series):
        yield list(series[:origin]), list(series[origin : origin + horizon])
        origin += step
