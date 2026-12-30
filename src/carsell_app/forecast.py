"""BD-02 · 单一车型的 12 个月预测产出与三态降级（纯标准库）。

V1 唯一方法为 `seasonal_naive(period=12)`，与 horizon=12、历史下限 12 一致；
不使用未来信息、不编造数值、不设精度阈值、不给「优于基线」结论。
三态语义与前端 `getForecast(d, model_id)`（含非成功态的 `reason`）完全同形。
"""

import math

from .baseline import seasonal_naive
from .contract import (
    ContractError,
    history_series,
    is_non_negative,
    month_at,
    month_index,
    validate_contract,
    validate_forecast_entry,
)

METHOD = "seasonal_naive"
METHOD_VERSION = "seasonal-naive-p12-h12-v1"
PERIOD = 12
HORIZON = 12
MIN_HISTORY = 12

INSUFFICIENT_HISTORY = "历史数据不足或存在中断，无法给出可靠预测；不以 0 或均值补齐，也不输出编造数值。"
INSUFFICIENT_ENTRY = "该车暂无预置预测结果，数据不足，不输出编造数值。"


def build_trace(d, method_version, parameters_snapshot, generated_at):
    """构造 5 字段最小留痕集；值全部来自实际入参/契约，不编造方法名或版本号。"""
    values = (
        d["meta"]["data_version"],
        method_version,
        parameters_snapshot,
        d["meta"]["measure_type"],
        generated_at,
    )
    if any(not isinstance(v, str) or not v.strip() for v in values):
        raise ContractError("留痕 5 字段必须来自实际入参且非空")
    return dict(zip(
        ("data_version", "method_version", "parameters_snapshot", "measure_type", "generated_at"),
        values,
    ))


def eligible_history(d, model_id):
    """返回合格的末段历史值列表；不合格返回 None（不补 0、不补均值）。"""
    hist = history_series(d, model_id)
    if len(hist) < MIN_HISTORY:
        return None
    last = hist[-MIN_HISTORY:]
    if any(point["value"] is None for point in last):
        return None
    return [point["value"] for point in hist]


def build_forecast_entry(d, model_id):
    """由历史序列产出 `{measure_type, points:[12×{month,value}]}`；不合格返回 None。

    第 i 步读取 vals[-12]（上一周期同位置），对 i<12 恒落在历史值内，
    因此 12 点只依赖历史，不存在未来信息泄漏。
    """
    vals = eligible_history(d, model_id)
    if vals is None:
        return None
    hist = history_series(d, model_id)
    base = month_index(hist[-1]["month"]) + 1
    produced = []
    for i in range(HORIZON):
        value = seasonal_naive(vals, period=PERIOD)
        if not is_non_negative(value) or not math.isfinite(value):
            raise ContractError("预测产出非有限非负数，拒绝写出")
        vals.append(value)
        produced.append({"month": month_at(base + i), "value": value})
    return {"measure_type": d["meta"]["measure_type"], "points": produced}


def build_forecast_entries(d, model_ids):
    """批量仅供离线生成器使用（非端点、非多选消费），逐车调用单模型函数。"""
    entries = {}
    for model_id in model_ids:
        entry = build_forecast_entry(d, model_id)
        if entry is not None:
            entries[model_id] = entry
    return entries


def forecast_status(d, model_id):
    """IF-03 同形：success 带 12 点 + trace；insufficient/error 带 reason 且不带 points。"""
    try:
        validate_contract(d)
        model_ids = {m["model_id"] for m in d["models"]}
        if not isinstance(model_id, str) or model_id not in model_ids:
            return {"status": "error", "reason": "车型标识无效，无法读取预测结果。"}
        hist = history_series(d, model_id)
        last12 = hist[-MIN_HISTORY:]
        if len(hist) < MIN_HISTORY or any(p["value"] is None for p in last12):
            return {"status": "insufficient", "reason": INSUFFICIENT_HISTORY}
        entry = d["forecasts"].get(model_id)
        if entry is None:
            return {"status": "insufficient", "reason": INSUFFICIENT_ENTRY}
        ok, message = validate_forecast_entry(d, model_id, entry)
        if not ok:
            return {"status": "error", "reason": "预测结果校验失败：" + message + "。"}
        return {
            "status": "success",
            "points": [dict(p) for p in entry["points"]],
            "trace": dict(d["trace"]),
        }
    except (ContractError, ValueError, TypeError, KeyError, ArithmeticError) as exc:
        return {"status": "error", "reason": "契约校验或预测计算失败：" + str(exc)}
