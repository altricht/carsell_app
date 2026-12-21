"""BM-02 响应归一化：四要素、口径一致性与配置三元组。

「未知即显式」：缺失/未识别一律标注为未配置/未知，进入占位/禁用与
「数值判定未启用」态；不补零、不补猜测值、不假定口径相同、不内置换算系数。
物理字段名待 BO-4/O16/DO-2，本模块只处理语义角色与其可注入别名。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from .errors import (
    JUDGEMENT_DISABLED,
    MEASURE_UNCONFIGURED,
    PLACEHOLDER,
    VERSION_UNCONFIGURED,
    validation_error,
)

# DRD 4.3 六类口径；与 `carsell/web/contract/normalize.js` 观察值一致。
MEASURE_TYPES = {
    "wholesale": "批发",
    "retail": "零售",
    "insurance": "上险",
    "delivery": "交付",
    "order": "订单",
    "export": "出口",
}

# 语义角色可注入别名（物理字段名关闭后只改 B0 层，不改 B1~B5）
_ALIASES = {
    "measure": ("measure_type", "measureType", "measure"),
    "p10": ("p10", "P10", "lower"),
    "p50": ("p50", "P50", "point", "median"),
    "p90": ("p90", "P90", "upper"),
    "assumptions": ("assumptions", "assumption"),
    "version": ("version", "versions"),
    "config_value": ("value", "threshold", "coefficient"),
    "config_source": ("source", "origin"),
    "config_status": ("status", "fillStatus", "filled"),
}

# 配置项状态语义（5.5「配置项」状态机语义，非终态命名定稿）
CONFIG_STATES = ("未回填", "已回填（来源可追溯）", "生效")
FILLED_STATE = "已回填（来源可追溯）"
EFFECTIVE_STATE = "生效"
UNFILLED_STATE = "未回填"

# 任务状态语义（5.5；终态命名待 DO-3/BO-3，这里只表达状态流转语义）
TASK_STATES = ("待执行", "运行中", "成功", "失败", "失败告警")
UNKNOWN_STATE = "未知"


def _is_blank(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == "" or value.strip() == PLACEHOLDER
    if isinstance(value, (int, float)):
        return value != value  # NaN 视为空白，不引入任何数值阈值
    return False


def _pick(obj: dict, keys: tuple[str, ...]) -> object:
    for key in keys:
        if key in obj:
            return obj[key]
    return None


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def normalize_measure_type(raw: object) -> dict:
    """口径标识 → {value, label, configured}；未知不猜测、不默认口径。"""
    if _is_blank(raw):
        return {"value": None, "label": MEASURE_UNCONFIGURED, "configured": False}
    key = str(raw).strip().lower()
    if key in MEASURE_TYPES:
        return {"value": key, "label": MEASURE_TYPES[key], "configured": True}
    return {"value": key, "label": f"口径未识别（{key}）", "configured": False}


def validate_measure(raw: object) -> str:
    """服务端强制点：未知/缺失/未识别口径明确拒绝，不静默汇总。"""
    measure = normalize_measure_type(raw)
    if not measure["configured"]:
        raise validation_error(f"口径标识无效：{measure['label']}；口径字典六类见主数据服务")
    return measure["value"]


def check_measure_consistency(items: list[dict] | None) -> dict:
    """跨口径汇总前校验（HB-1/BHB-3）；未知口径不得被静默视为相同。"""
    measures = [normalize_measure_type(_pick(item or {}, _ALIASES["measure"])) for item in (items or [])]
    distinct = list(dict.fromkeys(m["value"] for m in measures if m["configured"]))
    if len(distinct) > 1:
        return {"ok": False, "conflict": True, "message": "跨口径混加被拒绝，请先按口径字典换算并标注", "measures": distinct}
    if any(not m["configured"] for m in measures) or not distinct:
        return {"ok": False, "conflict": False, "message": MEASURE_UNCONFIGURED, "measures": distinct}
    return {"ok": True, "conflict": False, "message": None, "measures": distinct}


@dataclass(frozen=True)
class IntervalView:
    p10: float | None
    p50: float | None
    p90: float | None

    @property
    def present(self) -> bool:
        return all(value is not None for value in (self.p10, self.p50, self.p90))

    def as_dict(self) -> dict:
        return {"p10": self.p10, "p50": self.p50, "p90": self.p90, "present": self.present}


def normalize_interval(raw: object) -> IntervalView:
    """P10/P50/P90；缺任一即不完整，不补零、不补猜测值。"""
    obj = raw if isinstance(raw, dict) else {}
    return IntervalView(
        p10=_finite(_pick(obj, _ALIASES["p10"])),
        p50=_finite(_pick(obj, _ALIASES["p50"])),
        p90=_finite(_pick(obj, _ALIASES["p90"])),
    )


@dataclass(frozen=True)
class VersionView:
    data: object
    feature: object
    model: object
    params: object
    active_pointer: object
    operator: object
    time: object

    @property
    def present(self) -> bool:
        return not any(_is_blank(v) for v in (self.data, self.feature, self.model, self.params))

    @property
    def display(self) -> str:
        return "四版本信息齐备" if self.present else VERSION_UNCONFIGURED

    def as_dict(self) -> dict:
        return {
            "data_version": self.data,
            "feature_version": self.feature,
            "model_version": self.model,
            "params_snapshot": self.params,
            "active_pointer": self.active_pointer,
            "operator": self.operator,
            "time": self.time,
            "present": self.present,
            "display": self.display,
        }


def normalize_version(raw: object) -> VersionView:
    obj = raw if isinstance(raw, dict) else {}
    pick = lambda key: obj.get(key, obj.get(_camel(key)))
    return VersionView(
        data=pick("data_version"),
        feature=pick("feature_version"),
        model=pick("model_version"),
        params=pick("params_snapshot"),
        active_pointer=pick("active_pointer"),
        operator=obj.get("operator"),
        time=obj.get("time"),
    )


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(part.capitalize() for part in rest)


@dataclass(frozen=True)
class ConfigView:
    key: str
    value: object
    source: str | None
    status: str
    display: str
    judgement_enabled: bool
    effective_time: object = None
    operator: object = None

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "value": self.value,
            "source": self.source,
            "status": self.status,
            "display": self.display,
            "judgement_enabled": self.judgement_enabled,
            "effective_time": self.effective_time,
            "operator": self.operator,
            "judgement_note": None if self.judgement_enabled else JUDGEMENT_DISABLED,
        }


def normalize_config(raw: object, key: str | None = None) -> ConfigView:
    """配置项三元组「值/来源/回填状态」；未回填绝不产生数值判定。"""
    obj = raw if isinstance(raw, dict) else {}
    value = _pick(obj, _ALIASES["config_value"])
    source = _pick(obj, _ALIASES["config_source"])
    status = _pick(obj, _ALIASES["config_status"])
    filled = status in ("filled", FILLED_STATE, EFFECTIVE_STATE, True)
    usable = filled and not _is_blank(value) and not _is_blank(source) and not _is_blank(status)
    return ConfigView(
        key=key or obj.get("key") or obj.get("name") or "配置项",
        value=value if usable else None,
        source=None if _is_blank(source) else str(source),
        status=(EFFECTIVE_STATE if status == EFFECTIVE_STATE else FILLED_STATE) if usable else UNFILLED_STATE,
        display=str(value) if usable else PLACEHOLDER,
        judgement_enabled=usable,
        effective_time=obj.get("effective_time"),
        operator=obj.get("operator"),
    )


@dataclass(frozen=True)
class ResultView:
    measure: dict
    point: float | None
    interval: IntervalView
    assumptions: str | None
    version: VersionView
    missing: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.missing

    @property
    def four_elements(self) -> dict:
        return {
            "measure": self.measure,
            "point": self.point,
            "interval": self.interval.as_dict(),
            "assumptions": self.assumptions,
            "version": self.version.as_dict(),
        }

    def as_dict(self) -> dict:
        return {
            "measure": self.measure,
            "point": self.point,
            "interval": self.interval.as_dict(),
            "assumptions": self.assumptions,
            "version": self.version.as_dict(),
            "missing": list(self.missing),
            "complete": self.complete,
            "fourElements": self.four_elements,
        }


def normalize_result(raw: object) -> ResultView:
    """四要素为一个完整性单元；缺任一不得标为「完整结果」。"""
    obj = raw if isinstance(raw, dict) else {}
    measure = normalize_measure_type(_pick(obj, _ALIASES["measure"]))
    point = _finite(obj.get("point", _pick(obj, ("p50", "forecast"))))
    interval_source = obj.get("interval", obj.get("quantiles", obj))
    interval = normalize_interval(interval_source)
    assumptions_raw = _pick(obj, _ALIASES["assumptions"])
    assumptions = None if _is_blank(assumptions_raw) else str(assumptions_raw)
    version = normalize_version(_pick(obj, _ALIASES["version"]))
    missing: list[str] = []
    if not measure["configured"]:
        missing.append("口径标识")
    if point is None or not interval.present:
        missing.append("点预测与 P10/P50/P90 区间")
    if assumptions is None:
        missing.append("假设说明")
    if not version.present:
        missing.append("版本标识")
    return ResultView(measure, point, interval, assumptions, version, missing)


def require_four_elements(raw: object) -> ResultView:
    """结果查询与导出共用的完整性校验（BM-02/BM-09），失败不返回部分结果。"""
    view = normalize_result(raw)
    if not view.complete:
        raise validation_error("结果四要素不齐备，不得标为完整结果；缺失：" + "、".join(view.missing))
    return view


def normalize_task_state(raw: object) -> str:
    return raw if raw in TASK_STATES else UNKNOWN_STATE


def parse_moment(value: object) -> datetime | None:
    """统一把生效区间/豁免期限解析为 timezone-aware 时间；无法解析返回 None（不猜测、不用字典序）。

    BR-09：主数据生效区间与豁免过期判定都经此处，避免 `2026-01-01` 与
    `2026-01-01T00:00:00+00:00` 得到相反结论、非补零格式被误判。
    """
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def format_value(value: object, measure_label: str = MEASURE_UNCONFIGURED) -> str:
    """数值显示一律带口径标注；缺失显示占位，不做任何数值判定。"""
    if _finite(value) is None:
        return f"{PLACEHOLDER}（口径：{measure_label}）"
    return f"{value}（口径：{measure_label}）"
