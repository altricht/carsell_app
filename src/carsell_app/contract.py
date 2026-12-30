"""BD-01 · IF-01 契约全量校验与只读派生（纯标准库）。

与前端 `web/assets/report.js` 的 `validateContract` / `validateForecastEntry` /
`historyPoints` / `deriveCandidates` 规则逐条对齐；口径校验复用同包内与
`carsell` 基础件同形的 `measures.py`（validate_measure / assert_same_measure）。
本模块只读：不修改传入对象、不写文件、不发起网络调用、不新增必备字段。
"""

import json
import math
import re
from pathlib import Path

from .measures import MeasureError, assert_same_measure, validate_measure

CATEGORIES = ("乘用车", "SUV", "MPV", "双门轿跑", "房车", "越野车")
TOP_LEVEL_KEYS = ("meta", "categories", "makers", "models", "sales", "forecasts", "trace")
TRACE_KEYS = ("data_version", "method_version", "parameters_snapshot", "measure_type", "generated_at")
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
MAX_MONTH_SPAN = 600


class ContractError(ValueError):
    """契约违规统一异常类型，消息可读、不含内部堆栈细节。"""


def _fail(message):
    raise ContractError(message)


def _non_empty_str(value):
    return isinstance(value, str) and bool(value.strip())


def is_month(value):
    """月份字符串须匹配 YYYY-MM 且月份在 01..12。"""
    return isinstance(value, str) and MONTH_RE.match(value) is not None


def is_non_negative(value):
    """销量/预测值须为有限的非负数；bool 与 NaN/inf 一律拒绝。"""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def month_index(month):
    """YYYY-MM -> 绝对月序号（与前端 monthIndex 同算法）。"""
    if not is_month(month):
        _fail("月份格式非法：%r" % (month,))
    return int(month[:4]) * 12 + int(month[5:7]) - 1


def month_at(index):
    """绝对月序号 -> YYYY-MM（与前端 monthAt 同算法）。"""
    return "%04d-%02d" % (index // 12, index % 12 + 1)


def next_month(month):
    return month_at(month_index(month) + 1)


def load_contract(path):
    """UTF-8 读取 JSON 契约；解析/读取失败抛 ContractError，绝不返回半份数据。"""
    try:
        with Path(path).open(encoding="utf-8") as fp:
            data = json.load(fp)
    except (OSError, ValueError) as exc:
        _fail("契约读取或 JSON 解析失败：%s" % exc)
    if not isinstance(data, dict):
        _fail("数据契约不是有效对象")
    return data


def _check_meta(meta):
    if not isinstance(meta, dict):
        _fail("meta 必须是对象")
    try:
        measure = validate_measure(meta.get("measure_type"))
    except MeasureError as exc:
        _fail("meta.measure_type 非法：%s" % exc)
    for key in ("data_version", "generated_at", "source_kind", "source_note"):
        if not _non_empty_str(meta.get(key)):
            _fail("meta.%s 缺失或非字符串" % key)
    if meta["source_kind"] == "sample":
        if "样例" not in meta["source_note"] or "非真实市场统计" not in meta["source_note"]:
            _fail("样例契约的 source_note 必须显著标注「样例数据 · 非真实市场统计」")
        if not meta["data_version"].startswith("sample-"):
            _fail("样例契约的 data_version 必须以 sample- 开头")
    return measure


def _check_makers_models(data):
    makers = data["makers"]
    models = data["models"]
    if not isinstance(makers, list) or not isinstance(models, list):
        _fail("makers / models 必须为数组")
    maker_names = set()
    maker_ids = set()
    for i, maker in enumerate(makers):
        if not isinstance(maker, dict):
            _fail("第 %d 个厂商条目不是对象" % i)
        if not _non_empty_str(maker.get("maker_id")) or not _non_empty_str(maker.get("name")):
            _fail("第 %d 个厂商的 maker_id / name 缺失" % i)
        if maker["name"] in maker_names or maker["maker_id"] in maker_ids:
            _fail("厂商条目重复：%s" % maker["name"])
        maker_names.add(maker["name"])
        maker_ids.add(maker["maker_id"])
    model_ids = set()
    for i, model in enumerate(models):
        if not isinstance(model, dict):
            _fail("第 %d 个车型条目不是对象" % i)
        if not _non_empty_str(model.get("model_id")):
            _fail("第 %d 个车型 model_id 缺失" % i)
        if not _non_empty_str(model.get("name")):
            _fail("车型名称缺失：%s" % model["model_id"])
        if model["model_id"] in model_ids:
            _fail("车型 model_id 重复：%s" % model["model_id"])
        if model.get("category") not in CATEGORIES:
            _fail("6 类之外的分类值被拒绝：%r" % (model.get("category"),))
        if model.get("maker") not in maker_names:
            _fail("车型厂商不在厂商清单内：%r" % (model.get("maker"),))
        model_ids.add(model["model_id"])
    return maker_names, model_ids


def _check_sales(data, measure, model_ids):
    facts = data["sales"]
    if not isinstance(facts, list):
        _fail("sales 必须为数组")
    try:
        assert_same_measure(facts)
    except (MeasureError, KeyError, TypeError) as exc:
        _fail("销量事实口径校验失败：%s" % exc)
    seen = set()
    for i, fact in enumerate(facts):
        if not isinstance(fact, dict):
            _fail("第 %d 条销量事实不是对象" % i)
        if fact.get("model_id") not in model_ids:
            _fail("销量事实指向未知车型：%r" % (fact.get("model_id"),))
        if fact.get("measure_type") != measure:
            _fail("销量事实口径与全站口径不一致：%r" % (fact.get("measure_type"),))
        if not is_month(fact.get("month")):
            _fail("月份格式非法：%r" % (fact.get("month"),))
        if not is_non_negative(fact.get("volume")):
            _fail("销量数值必须非负且有限：%r" % (fact.get("volume"),))
        key = (fact["model_id"], fact["month"])
        if key in seen:
            _fail("重复的月度销量事实：%s|%s" % key)
        seen.add(key)


def _check_trace(data, measure):
    trace = data["trace"]
    if not isinstance(trace, dict):
        _fail("trace 必须是对象")
    for key in TRACE_KEYS:
        if not _non_empty_str(trace.get(key)):
            _fail("trace 缺少留痕字段 %s" % key)
    if trace["measure_type"] != measure:
        _fail("trace 口径与全站口径不一致")
    if trace["data_version"] != data["meta"]["data_version"]:
        _fail("trace.data_version 与 meta.data_version 不一致")


def validate_forecast_entry(d, model_id, entry):
    """12 点契约校验，返回 (ok, message)；与前端 validateForecastEntry 同规则。

    可选区间字段（Q9 未关闭）存在时忽略，不作为必备项，也不虚构区间数值。
    """
    if not isinstance(entry, dict):
        return False, "预测条目缺失"
    if entry.get("measure_type") != d["meta"]["measure_type"]:
        return False, "预测口径与历史不一致"
    points = entry.get("points")
    if not isinstance(points, list) or len(points) != 12:
        return False, "预测点数必须为 12"
    try:
        hist = history_series(d, model_id)
    except ContractError as exc:
        return False, str(exc)
    if not hist:
        return False, "该车无历史序列"
    expected = next_month(hist[-1]["month"])
    if not isinstance(points[0], dict) or points[0].get("month") != expected:
        return False, "起算月应为 " + expected
    for i, point in enumerate(points):
        if not isinstance(point, dict) or not is_month(point.get("month")):
            return False, "预测月份格式非法"
        if i > 0 and point["month"] != next_month(points[i - 1]["month"]):
            return False, "预测月份不连续"
        if not is_non_negative(point.get("value")):
            return False, "预测值必须非负且有限"
    return True, ""


def validate_contract(d):
    """全量校验 IF-01，通过时返回原对象；任一违规立即抛 ContractError。"""
    if not isinstance(d, dict):
        _fail("数据契约不是有效对象")
    for key in TOP_LEVEL_KEYS:
        if key not in d:
            _fail("数据契约缺少 " + key)
    measure = _check_meta(d["meta"])
    categories = d["categories"]
    if not isinstance(categories, list) or len(categories) != 6:
        _fail("categories 必须恰为 6 类")
    if set(categories) != set(CATEGORIES) or len(set(categories)) != 6:
        _fail("categories 必须恰为 6 类且与需求原话逐字一致")
    maker_names, model_ids = _check_makers_models(d)
    _check_sales(d, measure, model_ids)
    forecasts = d["forecasts"]
    if not isinstance(forecasts, dict):
        _fail("forecasts 必须是对象")
    for model_id, entry in forecasts.items():
        if model_id not in model_ids:
            _fail("预测结果指向未知车型：%r" % (model_id,))
        ok, message = validate_forecast_entry(d, model_id, entry)
        if not ok:
            _fail("%s：%s" % (model_id, message))
    _check_trace(d, measure)
    return d


def history_series(d, model_id):
    """该车的等距月度序列；缺失月以 value=None 显式标注，绝不以 0 填充。"""
    facts = [f for f in d["sales"] if f.get("model_id") == model_id]
    if not facts:
        return []
    by_month = {}
    first = last = None
    for fact in facts:
        by_month[fact["month"]] = fact["volume"]
        if first is None or fact["month"] < first:
            first = fact["month"]
        if last is None or fact["month"] > last:
            last = fact["month"]
    start, end = month_index(first), month_index(last)
    if end - start > MAX_MONTH_SPAN:
        _fail("月份跨度过大，拒绝派生序列")
    return [
        {"month": month_at(i), "value": by_month.get(month_at(i))}
        for i in range(start, end + 1)
    ]


def derive_candidates(d, category=None, maker=None):
    """按分类/厂商派生候选车集合（只读视图，返回条目副本，不落库、不改契约）。"""
    if category is not None and category not in CATEGORIES:
        _fail("6 类之外的分类值被拒绝：%r" % (category,))
    maker_names = {m["name"] for m in d["makers"]}
    if maker is not None and maker not in maker_names:
        _fail("厂商不在厂商清单内：%r" % (maker,))
    return [
        dict(model)
        for model in d["models"]
        if (category is None or model["category"] == category)
        and (maker is None or model["maker"] == maker)
    ]
