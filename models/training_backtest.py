"""BM-12 建模六层路线、滚动原点回测、实验记录、模型注册表与分层报告。

DRD 6.3 六层路线可插拔；只用滚动原点切分（禁随机切分）；报告只出数值、
四类车型分层评估与冷启动单独结论为结构性必做项，不写阈值达标结论。
指标计算不内置任何验收阈值（与既有 metrics.py 约定一致），本实现独立编写，
不迁移 `carsell` 仓库文件（BO-14）。
"""

from __future__ import annotations

import math
from typing import Callable

from contracts.errors import BackendError, PERMISSION_DENIED, VALIDATION_ERROR
from governance.authz_audit import AuthzAudit, require_params
from governance.observability import Observability
from store.domains import DomainStore

MODEL_LAYERS = ("基线层", "统计/时序层", "机器学习层", "冷启动层", "区间层", "约束层")
STRESS_WINDOWS = ("政策冲击期", "价格战期", "春节期")
STRATA = ("长历史稳定车型", "改款换代", "全新冷启动", "长尾低销量")
COLD_START_STRATUM = "全新冷启动"
METRIC_NAMES = ("wape", "mape", "rmse", "mae", "bias", "pinball_loss", "interval_coverage", "hierarchy_error", "baseline_improvement")


# ---------- 纯数值指标（无阈值、无达标判定） ----------
def wape(actual: list[float], forecast: list[float]) -> float | None:
    denominator = sum(abs(a) for a in actual)
    return None if denominator == 0 else sum(abs(a - f) for a, f in zip(actual, forecast)) / denominator


def mape(actual: list[float], forecast: list[float]) -> float | None:
    pairs = [(a, f) for a, f in zip(actual, forecast) if a != 0]
    return None if not pairs else sum(abs((a - f) / a) for a, f in pairs) / len(pairs)


def rmse(actual: list[float], forecast: list[float]) -> float | None:
    return None if not actual else math.sqrt(sum((a - f) ** 2 for a, f in zip(actual, forecast)) / len(actual))


def mae(actual: list[float], forecast: list[float]) -> float | None:
    return None if not actual else sum(abs(a - f) for a, f in zip(actual, forecast)) / len(actual)


def bias(actual: list[float], forecast: list[float]) -> float | None:
    return None if not actual else sum(f - a for a, f in zip(actual, forecast)) / len(actual)


def pinball_loss(actual: list[float], quantiles: list[dict]) -> float | None:
    """P10/P50/P90 分位数质量；0.1/0.5/0.9 为 DRD 定义的分位水平，非验收阈值。"""
    levels = (("p10", 0.1), ("p50", 0.5), ("p90", 0.9))
    total, count = 0.0, 0
    for value, row in zip(actual, quantiles):
        for key, level in levels:
            q = row.get(key)
            if q is None:
                continue
            delta = value - float(q)
            total += max(level * delta, (level - 1) * delta)
            count += 1
    return None if count == 0 else total / count


def interval_coverage(actual: list[float], quantiles: list[dict]) -> float | None:
    pairs = [(a, row) for a, row in zip(actual, quantiles) if row.get("p10") is not None and row.get("p90") is not None]
    return None if not pairs else sum(1 for a, row in pairs if row["p10"] <= a <= row["p90"]) / len(pairs)


def hierarchy_error(children: list[float], parent: float) -> float | None:
    return abs(sum(children) - parent)


def baseline_improvement(metric: float | None, baseline_metric: float | None) -> float | None:
    if metric is None or baseline_metric in (None, 0):
        return None
    return (baseline_metric - metric) / baseline_metric


def percentile(sorted_values: list[float], level: float) -> float | None:
    if not sorted_values:
        return None
    position = (len(sorted_values) - 1) * level
    lower, upper = math.floor(position), math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * (position - lower)


# ---------- 可插拔六层路线 ----------
class ModelLayer:
    name = "base"

    def run(self, payload: dict, context: dict | None = None) -> dict:  # pragma: no cover - 接口
        raise NotImplementedError


class PassThroughLayer(ModelLayer):
    """统计/时序、机器学习、冷启动、约束层的可插拔占位；替换无需改领域服务。"""

    def __init__(self, layer_name: str) -> None:
        self.name = layer_name

    def run(self, payload: dict, context: dict | None = None) -> dict:
        return payload


class BaselineLayer(ModelLayer):
    """基线层：同期比 / 移动平均 / 上一版本人工预测，只用已声明的历史值。"""

    name = "基线层"

    def run(self, payload: dict, context: dict | None = None) -> dict:
        history = [float(value) for value in (payload.get("history") or []) if isinstance(value, (int, float))]
        if not history:
            return {**payload, "point": None, "samples": []}
        moving = sum(history) / len(history)
        same_period = payload.get("same_period_value")
        previous_manual = payload.get("previous_version_manual")
        candidates = [moving, float(same_period)] if isinstance(same_period, (int, float)) else [moving]
        if isinstance(previous_manual, (int, float)):
            candidates.append(float(previous_manual))
        return {**payload, "point": sum(candidates) / len(candidates), "samples": history}


class IntervalLayer(ModelLayer):
    """区间层：由历史样本计算 P10/P50/P90；缺样本即不完整，不补零。"""

    name = "区间层"

    def run(self, payload: dict, context: dict | None = None) -> dict:
        samples = sorted(payload.get("samples") or [])
        interval = {
            "p10": percentile(samples, 0.1),
            "p50": percentile(samples, 0.5),
            "p90": percentile(samples, 0.9),
        }
        point = payload.get("point")
        return {**payload, "point": point if point is not None else interval["p50"], "interval": interval}


class LayerRoute:
    """建模六层路线容器；`replace()` 可整体替换任一层实现（AC-BS-06、DP-B6）。"""

    def __init__(self) -> None:
        self.layers: list[ModelLayer] = [
            BaselineLayer(),
            PassThroughLayer(MODEL_LAYERS[1]),
            PassThroughLayer(MODEL_LAYERS[2]),
            PassThroughLayer(MODEL_LAYERS[3]),
            IntervalLayer(),
            PassThroughLayer(MODEL_LAYERS[5]),
        ]

    def describe(self) -> list[dict]:
        return [
            {"layer": MODEL_LAYERS[i], "impl": layer.name, "replaceable": True}
            for i, layer in enumerate(self.layers)
        ]

    def replace(self, index: int, layer: ModelLayer) -> None:
        if index < 0 or index >= len(MODEL_LAYERS):
            raise BackendError(VALIDATION_ERROR, f"建模层序号越界：{index}")
        self.layers[index] = layer

    def predict(self, payload: dict, context: dict | None = None) -> dict:
        result = dict(payload)
        for layer in self.layers:
            result = layer.run(result, context)
        return {"point": result.get("point"), "interval": result.get("interval") or {}, "layers": [layer.name for layer in self.layers]}


# ---------- 滚动原点与压力窗口 ----------
def rolling_origin_splits(timeline: list, origins: list[int]) -> list[dict]:
    """滚动原点切分（禁随机切分）；origin 单调、不越界、训练仅含过去。"""
    if any(not isinstance(o, int) or o <= 0 or o >= len(timeline) for o in origins):
        raise BackendError(VALIDATION_ERROR, "滚动原点必须位于时间轴内部且为正整数")
    if origins != sorted(set(origins)):
        raise BackendError(VALIDATION_ERROR, "滚动原点必须单调递增且不重复")
    splits = []
    for index, origin in enumerate(origins):
        end = origins[index + 1] if index + 1 < len(origins) else len(timeline)
        splits.append({"origin": origin, "train": list(timeline[:origin]), "test": list(timeline[origin:end])})
    return splits


class ExperimentRecorder:
    def __init__(self, store: DomainStore, authz: AuthzAudit, clock: Callable[[], str]) -> None:
        self.store = store
        self.authz = authz
        self.clock = clock

    def record(self, params: dict, actor=None) -> dict:
        """实验记录写入参数、随机种子、版本与三项时间声明（无未来信息泄漏）。"""
        obj = require_params(params, "experiment_id", "parameters", "seed", "versions", "available_start", "data_arrival_lag", "event_publish_time")
        record = {
            "experiment_id": obj["experiment_id"],
            "parameters": dict(obj["parameters"]),
            "seed": obj["seed"],
            "versions": dict(obj["versions"]),
            "available_start": obj["available_start"],
            "data_arrival_lag": obj["data_arrival_lag"],
            "event_publish_time": obj["event_publish_time"],
            "stress_windows": list(params.get("stress_windows") or STRESS_WINDOWS),
            "splits": params.get("splits"),
            "operator": actor.name if actor else None,
            "time": self.clock(),
        }
        self.store.append("experiments", record)
        self.authz.audit(actor, "experiment-record", obj["experiment_id"], "登记")
        return record


class TrainingBacktest:
    def __init__(
        self,
        store: DomainStore,
        authz: AuthzAudit,
        monitor: Observability,
        clock: Callable[[], str],
        route: LayerRoute | None = None,
    ) -> None:
        self.store = store
        self.authz = authz
        self.monitor = monitor
        self.clock = clock
        self.route = route or LayerRoute()
        self.experiments = ExperimentRecorder(store, authz, clock)

    # ---------- 模型注册表（model.submit / model.approve） ----------
    def submit(self, params: dict, actor=None) -> dict:
        obj = require_params(params, "experiment_id", "model_id", "version", "parameters", "seed", "versions", "available_start", "data_arrival_lag", "event_publish_time")
        self.experiments.record(obj, actor)
        record = {
            "model_id": obj["model_id"],
            "version": obj["version"],
            "parameters": dict(obj["parameters"]),
            "seed": obj["seed"],
            "versions": dict(obj["versions"]),
            "operator": actor.name if actor else None,
            "time": self.clock(),
        }
        self.store.set_state("model", "models", obj["model_id"], "已注册", **record)
        self.authz.audit(actor, "model-register", obj["model_id"], "已注册", {"version": obj["version"]})
        self.monitor.record("model-accuracy", f"模型注册：{obj['model_id']}")
        return self.store.get("models", obj["model_id"])

    def approve(self, params: dict, actor=None) -> dict:
        obj = require_params(params, "model_id")
        if actor is None or not actor.sensitive:
            self.authz.audit(actor, "model-approval-denied", obj["model_id"], "拒绝", {"reason": "高敏操作需显式授权"})
            raise BackendError(PERMISSION_DENIED, "模型上线审批为高敏操作，需显式授权")
        current = self.store.get("models", obj["model_id"])
        if current is None:
            raise BackendError(VALIDATION_ERROR, f"模型未注册：{obj['model_id']}")
        self.store.transition("model", "models", obj["model_id"], "审批通过")
        self.store.transition("model", "models", obj["model_id"], "可上线")
        self.authz.audit(actor, "model-approval", obj["model_id"], "审批通过")
        return self.store.get("models", obj["model_id"])

    def approved_model_version(self) -> str | None:
        for row in self.store.list("models"):
            if row.get("state") == "可上线":
                return row.get("version")
        return None

    # ---------- 推理（供 BM-05 调用） ----------
    def predict(self, history: list, context: dict | None = None) -> dict:
        return self.route.predict({"history": history}, context)

    def replace_layer(self, index: int, layer: ModelLayer) -> None:
        self.route.replace(index, layer)

    # ---------- 分层回测报告（只出数值） ----------
    def build_report(self, report_id: str, samples: dict | None = None) -> dict:
        data = samples or {}
        strata = {}
        for name in STRATA:
            block = data.get(name) or {}
            actual = list(block.get("actual") or [])
            forecast = list(block.get("forecast") or [])
            quantiles = list(block.get("quantiles") or [])
            strata[name] = {
                "wape": wape(actual, forecast),
                "mape": mape(actual, forecast),
                "rmse": rmse(actual, forecast),
                "mae": mae(actual, forecast),
                "bias": bias(actual, forecast),
                "pinball_loss": pinball_loss(actual, quantiles),
                "interval_coverage": interval_coverage(actual, quantiles),
                "hierarchy_error": hierarchy_error(block.get("children") or [], block.get("parent")) if block.get("parent") is not None else None,
                "baseline_improvement": baseline_improvement(wape(actual, forecast), block.get("baseline_wape")),
            }
        report = {
            "report_id": report_id,
            "primary_metric": "wape",
            "metrics": list(METRIC_NAMES),
            "strata": strata,
            "cold_start": {"stratum": COLD_START_STRATUM, "metrics": strata[COLD_START_STRATUM], "separate_conclusion": True},
            "stress_windows": list(STRESS_WINDOWS),
            "split": "滚动原点（禁随机切分）",
            "note": "报告只出数值，不做阈值达标/不达标结论；阈值待 S7/S8 回填",
            "time": self.clock(),
        }
        self.store.append("backtest_reports", report)
        self.monitor.record("model-accuracy", f"分层回测报告生成：{report_id}")
        return report

    def report(self, params: dict | None = None, actor=None) -> list[dict]:
        obj = params or {}
        if obj.get("build"):
            return [self.build_report(require_params(obj, "report_id")["report_id"], obj.get("samples"))]
        wanted = obj.get("report_id")
        rows = self.store.read("backtest_reports")
        return [row for row in rows if wanted is None or row.get("report_id") == wanted]

    def describe(self) -> dict:
        return {"layers": self.route.describe(), "stress_windows": list(STRESS_WINDOWS), "strata": list(STRATA), "split": "滚动原点"}
