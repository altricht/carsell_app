"""BM-06 情景服务（S-06、AC-BS-07、BHB-7）。

FR-06 五类参数：价格/优惠、政策开关、竞品事件、产能上限、上市节奏（只登记语义键，
不内置参数数值）。基准只读快照与情景独立存储；情景不污染基准版本；删除显式留痕。
"""

from __future__ import annotations

from typing import Callable

from contracts.errors import BackendError, VALIDATION_ERROR
from contracts.normalize import normalize_result
from governance.authz_audit import AuthzAudit, require_params
from store.domains import DomainStore

SCENARIO_PARAMS = {
    "price_incentive": "价格/优惠",
    "policy_switch": "政策开关",
    "competitor_event": "竞品事件",
    "capacity_limit": "产能上限",
    "launch_pace": "上市节奏",
}


class ScenarioService:
    def __init__(self, store: DomainStore, authz: AuthzAudit, clock: Callable[[], str]) -> None:
        self.store = store
        self.authz = authz
        self.clock = clock

    def _base_snapshot(self, version_key: str) -> dict:
        rows = [row for row in self.store.read("results") if row.get("version_key") == version_key]
        if not rows:
            raise BackendError(VALIDATION_ERROR, f"基准版本不存在：{version_key}")
        return rows[-1]

    def save(self, params: dict, actor=None) -> dict:
        obj = require_params(params, "scenario_id", "name", "base_version")
        unknown = [key for key in (obj.get("parameters") or {}) if key not in SCENARIO_PARAMS]
        if unknown:
            raise BackendError(VALIDATION_ERROR, f"未知情景参数：{'、'.join(unknown)}")
        base = self._base_snapshot(obj["base_version"])
        self.store.set_state("scenario", "scenarios", obj["scenario_id"], "草稿")
        record = self.store.get("scenarios", obj["scenario_id"])
        record.update(
            {
                "name": obj["name"],
                "parameters": dict(obj.get("parameters") or {}),
                "parameter_labels": {key: SCENARIO_PARAMS[key] for key in (obj.get("parameters") or {})},
                "base_version": obj["base_version"],
                "base_snapshot": dict(base),  # 只读快照，情景不回写基准
                "measure_type": base.get("measure_type"),
                "operator": actor.name if actor else None,
                "time": self.clock(),
            }
        )
        self.store.put("scenarios", obj["scenario_id"], record)
        self.store.transition("scenario", "scenarios", obj["scenario_id"], "已命名保存")
        self.authz.audit(actor, "scenario-save", obj["scenario_id"], "已命名保存", {"base_version": obj["base_version"]})
        return self.store.get("scenarios", obj["scenario_id"])

    def compare(self, scenario_ids: list[str]) -> dict:
        if len(scenario_ids) < 2:
            raise BackendError(VALIDATION_ERROR, "情景对比至少需要 2 个情景")
        rows = []
        for sid in scenario_ids:
            row = self.store.get("scenarios", sid)
            if row is None:
                raise BackendError(VALIDATION_ERROR, f"情景不存在：{sid}")
            rows.append(row)
        base_versions = {row["base_version"] for row in rows}
        if len(base_versions) != 1:
            raise BackendError(VALIDATION_ERROR, "情景对比须基于同一基准版本")
        for row in rows:
            if row.get("state") == "已命名保存":
                self.store.transition("scenario", "scenarios", row["key"], "可对比")
        base_view = normalize_result(rows[0]["base_snapshot"])
        return {
            "scenario_ids": list(scenario_ids),
            "base_version": rows[0]["base_version"],
            "measure_type": rows[0]["measure_type"],
            "version": base_view.version.as_dict(),
            "differences": [
                {
                    "scenario_id": row["key"],
                    "parameters": row["parameters"],
                    "difference": None,  # 情景外生调整值由推理链路给出，不猜测
                    "note": "差异带口径与版本；情景外生调整结果由推理链路产生，不在此猜测数值",
                }
                for row in rows
            ],
        }

    def delete(self, params: dict, actor=None) -> dict:
        obj = require_params(params, "scenario_id")
        record = self.store.get("scenarios", obj["scenario_id"])
        if record is None:
            raise BackendError(VALIDATION_ERROR, f"情景不存在：{obj['scenario_id']}")
        self.store.transition("scenario", "scenarios", obj["scenario_id"], "已删除/失效")
        self.authz.audit(actor, "scenario-delete", obj["scenario_id"], "已删除/失效", {"base_version": record["base_version"]})
        return self.store.get("scenarios", obj["scenario_id"])

    def scenarios(self) -> list[dict]:
        return self.store.list("scenarios")
