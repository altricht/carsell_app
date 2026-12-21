"""BM-11 特征注册、白名单状态、离线/在线一致与漂移记录（S-03、AC-BD-06）。

入模特征白名单与先行指标滞后阶数属 S7 结论（BO-19/O7）：代码只登记
「待调研确认」状态，不假定 lead_index_* 指标显著或稳定，不内置漂移数值界。
"""

from __future__ import annotations

from typing import Callable

from contracts.errors import BackendError, VALIDATION_ERROR
from governance.authz_audit import AuthzAudit, require_params
from governance.observability import Observability
from store.domains import DomainStore

FEATURE_METADATA = ("feature_id", "definition", "source", "lag", "available_start")
WHITELIST_PENDING = "待调研确认（S7 特征有效性报告）"


class FeatureRegistry:
    def __init__(self, store: DomainStore, authz: AuthzAudit, monitor: Observability, clock: Callable[[], str]) -> None:
        self.store = store
        self.authz = authz
        self.monitor = monitor
        self.clock = clock

    def register(self, params: dict, actor=None) -> dict:
        obj = require_params(params, *FEATURE_METADATA, "version")
        record = {field: obj[field] for field in FEATURE_METADATA}
        record.update(
            {
                "version": obj["version"],
                "whitelist_status": obj.get("whitelist_status", WHITELIST_PENDING),
                "data_arrival_lag": obj.get("data_arrival_lag"),
                "event_publish_time": obj.get("event_publish_time"),
                "operator": actor.name if actor else None,
                "time": self.clock(),
                "note": "白名单/显著性/滞后阶数待 S7 回填，本实现不假定指标显著或稳定",
            }
        )
        self.store.put("features", obj["feature_id"], record)
        self.authz.audit(actor, "feature-register", obj["feature_id"], "登记", {"version": obj["version"]})
        return record

    def get(self, feature_id: str) -> dict | None:
        return self.store.get("features", feature_id)

    def all(self) -> list[dict]:
        return self.store.list("features")

    def check_offline_online(self, offline: dict, online: dict, actor=None) -> dict:
        """离线/在线取值比对；不一致触发漂移告警记录，不内置数值容差。"""
        keys = sorted(set(offline) | set(online))
        differences = [key for key in keys if offline.get(key) != online.get(key)]
        result = {
            "consistent": not differences,
            "differences": differences,
            "time": self.clock(),
            "note": "逐项一致性比对；量化容差待 S8/BO-18",
        }
        if differences:
            row = {"kind": "feature-drift", "differences": differences, "time": self.clock()}
            self.store.append("feature_drift", row)
            self.monitor.alert("feature-drift", "离线/在线特征取值不一致：" + "、".join(differences))
            self.authz.audit(actor, "feature-drift", "offline-online", "告警记录")
        self.store.append("consistency_checks", result)
        return result

    def record_drift(self, params: dict, actor=None) -> dict:
        obj = require_params(params, "feature_id")
        if self.get(obj["feature_id"]) is None:
            raise BackendError(VALIDATION_ERROR, f"特征未注册：{obj['feature_id']}")
        row = {"feature_id": obj["feature_id"], "detail": obj.get("detail"), "time": self.clock()}
        self.store.append("feature_drift", row)
        self.monitor.alert("feature-drift", f"特征漂移：{obj['feature_id']}")
        self.authz.audit(actor, "feature-drift", obj["feature_id"], "告警记录")
        return row

    def drift_records(self) -> list[dict]:
        return self.store.read("feature_drift")
