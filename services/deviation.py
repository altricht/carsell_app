"""BM-07 回填、偏差与归因服务（S-07、BUS-05、AC-BS-08、AC-BA-07）。

实际值回填 → 质量门禁 → 同口径/层级/版本对齐 → 偏差（只出数值）→
阈值已回填且来源可追溯时才启用数值判定并触发告警；未回填只给「数值判定未启用」。
归因含特征/事件/结构三类贡献且可追溯到具体特征或事件；告警确认/解除留痕。
"""

from __future__ import annotations

from typing import Callable

from contracts.errors import JUDGEMENT_DISABLED, BackendError, VALIDATION_ERROR
from contracts.normalize import require_four_elements
from governance.authz_audit import AuthzAudit, require_params
from governance.observability import Observability
from ingest.quality_gate import QualityGate
from services.master_config import MasterConfigService
from store.domains import DomainStore

ATTRIBUTION_KINDS = ("feature", "event", "structure")
ALERT_THRESHOLD_KEY = "deviation_alert_threshold"


class DeviationService:
    def __init__(
        self,
        store: DomainStore,
        authz: AuthzAudit,
        monitor: Observability,
        master: MasterConfigService,
        quality: QualityGate,
        clock: Callable[[], str],
    ) -> None:
        self.store = store
        self.authz = authz
        self.monitor = monitor
        self.master = master
        self.quality = quality
        self.clock = clock

    def _forecast(self, params: dict) -> dict:
        task_id = require_params(params, "task_id")["task_id"]
        version_key = params.get("version") or self.store.active_pointer("results")
        rows = [row for row in self.store.read("results") if row.get("task_id") == task_id and (version_key is None or row.get("version_key") == version_key)]
        if not rows:
            raise BackendError(VALIDATION_ERROR, "找不到同版本预测结果，无法计算偏差")
        return rows[-1]

    def backfill(self, params: dict, actor=None) -> dict:
        """入向接口语义：实际值回填触发偏差与告警（actuals-backfill 类别承载）。"""
        obj = require_params(params, "batch_id", "task_id", "actuals")
        forecast = self._forecast(obj)
        actuals = list(obj["actuals"])
        self.master.assert_same_measure(actuals)
        measure = self.master.assert_measure(obj.get("measure_type") or forecast["measure_type"])
        if measure != forecast["measure_type"]:
            from contracts.errors import MEASURE_CONFLICT
            raise BackendError(MEASURE_CONFLICT, "回填口径与预测结果口径不一致，被拒绝")
        if obj.get("level") and obj["level"] != forecast.get("level"):
            raise BackendError(VALIDATION_ERROR, "回填层级与预测结果层级不一致，被拒绝")

        report = self.quality.evaluate(obj["batch_id"], actuals, actor=actor, declared_measure=measure)
        self.quality.decide(report, obj.get("exemption_id"))

        view = require_four_elements(forecast)
        actual_value = obj.get("actual_value")
        deviation = None if not isinstance(actual_value, (int, float)) or view.point is None else actual_value - view.point
        attributions = {kind: list((obj.get("attributions") or {}).get(kind) or []) for kind in ATTRIBUTION_KINDS}
        for kind, entries in attributions.items():
            for entry in entries:
                if not entry.get("id") or entry.get("contribution") is None:
                    raise BackendError(VALIDATION_ERROR, f"归因 {kind} 贡献须可追溯到具体特征/事件 id 与贡献值")

        judgement = self.master.judgement(ALERT_THRESHOLD_KEY)
        alert_id = f"alert:{obj['batch_id']}"
        self.store.set_state("alert", "alerts", alert_id, "未触发", batch_id=obj["batch_id"], task_id=obj["task_id"])
        triggered = False
        if judgement["judgement_enabled"] and deviation is not None:
            threshold = judgement["value"]
            if isinstance(threshold, (int, float)) and abs(deviation) > abs(threshold):
                self.store.transition("alert", "alerts", alert_id, "已触发")
                triggered = True
                self.monitor.alert("model-accuracy", f"偏差超已回填且来源可追溯的阈值：{alert_id}")
        record = {
            "batch_id": obj["batch_id"],
            "task_id": obj["task_id"],
            "version": forecast["version_key"],
            "measure_type": measure,
            "level": forecast.get("level"),
            "actual_value": actual_value,
            "point": view.point,
            "deviation": deviation,
            "attributions": attributions,
            "judgement": "已启用" if judgement["judgement_enabled"] else JUDGEMENT_DISABLED,
            "threshold_source": judgement["source"],
            "alert_id": alert_id,
            "alert_state": self.store.get("alerts", alert_id)["state"],
            "time": self.clock(),
            "note": "偏差只出数值；未回填阈值不产生达标/不达标或超阈值结论",
        }
        self.store.append("deviations", record)
        self.authz.audit(actor, "actuals-backfill", obj["batch_id"], "登记", {"alert_state": record["alert_state"]})
        return {"deviation": record, "alert_triggered": triggered}

    def query(self, params: dict | None = None, actor=None) -> list[dict]:
        wanted = (params or {}).get("batch_id")
        rows = self.store.read("deviations")
        return [row for row in rows if wanted is None or row.get("batch_id") == wanted]

    def confirm_alert(self, params: dict, actor=None) -> dict:
        alert_id = require_params(params, "alert_id")["alert_id"]
        record = self.store.transition("alert", "alerts", alert_id, "已确认")
        self.authz.audit(actor, "alert-confirm", alert_id, "已确认")
        return record

    def release_alert(self, params: dict, actor=None) -> dict:
        alert_id = require_params(params, "alert_id")["alert_id"]
        current = self.store.get("alerts", alert_id)
        if current is None:
            raise BackendError(VALIDATION_ERROR, f"告警不存在：{alert_id}")
        target = "已解除/关闭"
        if current["state"] == "已触发":
            raise BackendError(VALIDATION_ERROR, "告警须先确认再解除")
        record = self.store.transition("alert", "alerts", alert_id, target)
        self.authz.audit(actor, "alert-release", alert_id, target)
        return record
