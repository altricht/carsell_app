"""BM-08 版本服务（S-08、AC-BS-09、AC-BT-06/07）。

冻结/对比/回滚/重放均为显式鉴权操作并留痕；回滚只切生效指针不删历史；
重放沿用历史四版本并产出新记录；冻结后覆盖写被拒绝。最终语义待 DO-7/BO-7。
"""

from __future__ import annotations

from typing import Callable

from contracts.errors import BackendError, VALIDATION_ERROR
from contracts.normalize import normalize_version
from governance.authz_audit import AuthzAudit, require_params
from governance.observability import Observability
from store.domains import DomainStore


class VersionService:
    def __init__(self, store: DomainStore, authz: AuthzAudit, monitor: Observability, clock: Callable[[], str]) -> None:
        self.store = store
        self.authz = authz
        self.monitor = monitor
        self.clock = clock

    def _result(self, version_key: str) -> dict:
        rows = [row for row in self.store.read("results") if row.get("version_key") == version_key]
        if not rows:
            raise BackendError(VALIDATION_ERROR, f"预测版本不存在：{version_key}")
        return rows[-1]

    def info(self, params: dict | None = None, actor=None) -> dict:
        rows = self.store.read("results")
        return {
            "versions": [
                {"version_key": row["version_key"], "four_versions": normalize_version(row["version"]).as_dict()}
                for row in rows
            ],
            "active_pointer": self.store.active_pointer("results"),
            "frozen": [row["version_key"] for row in rows if self.store.is_frozen("results", row["version_key"])],
            "states": self.store.list("versions"),
        }

    def freeze(self, params: dict, actor=None) -> dict:
        version_key = require_params(params, "version_key")["version_key"]
        self._result(version_key)
        self.store.freeze_version("results", version_key)
        task_id = self._result(version_key)["task_id"]
        current = self.store.get("versions", task_id)
        if current and current.get("state") == "已生成":
            self.store.transition("version", "versions", task_id, "已冻结")
        self.authz.audit(actor, "version-freeze", version_key, "已冻结")
        return {"version_key": version_key, "state": "已冻结", "history_preserved": True}

    def compare(self, params: dict, actor=None) -> dict:
        obj = require_params(params, "left", "right")
        left, right = self._result(obj["left"]), self._result(obj["right"])
        self.authz.audit(actor, "version-compare", f"{obj['left']}↔{obj['right']}", "对比")
        return {
            "left": obj["left"],
            "right": obj["right"],
            "measure_type_equal": left["measure_type"] == right["measure_type"],
            "different": [key for key in ("point", "interval", "assumptions", "version") if left.get(key) != right.get(key)],
            "four_versions": {"left": normalize_version(left["version"]).as_dict(), "right": normalize_version(right["version"]).as_dict()},
            "note": "版本差异只列语义差异项，不做达标结论",
        }

    def rollback(self, params: dict, actor=None) -> dict:
        version_key = require_params(params, "version_key")["version_key"]
        self._result(version_key)  # 历史必须存在
        self.store.set_active_pointer("results", version_key)
        task_id = self._result(version_key)["task_id"]
        current = self.store.get("versions", task_id)
        if current and current.get("state") in ("已生成", "已冻结"):
            self.store.transition("version", "versions", task_id, "可回滚")
            self.store.transition("version", "versions", task_id, "已冻结")
        self.authz.audit(actor, "version-rollback", version_key, "生效指针切换")
        return {"version_key": version_key, "active_pointer": self.store.active_pointer("results"), "history_preserved": True, "history_deleted": False}

    def replay(self, params: dict, actor=None) -> dict:
        """沿用历史四版本，产出新记录而非覆盖；同版本同参数数值一致（AC-BT-06）。"""
        obj = require_params(params, "version_key", "new_version_key")
        source = self._result(obj["version_key"])
        if self.store.is_frozen("results", obj["new_version_key"]):
            raise BackendError(VALIDATION_ERROR, f"目标版本已冻结：{obj['new_version_key']}")
        if any(row.get("version_key") == obj["new_version_key"] for row in self.store.read("results")):
            raise BackendError(VALIDATION_ERROR, f"重放目标版本已存在：{obj['new_version_key']}")
        record = {
            **source,
            "version_key": obj["new_version_key"],
            "replay_of": obj["version_key"],
            "operator": actor.name if actor else None,
            "time": self.clock(),
        }
        self.store.append_versioned("results", record, obj["new_version_key"])
        self.store.set_state("version", "versions", obj["new_version_key"], "已生成")
        self.store.transition("version", "versions", obj["new_version_key"], "可重放")
        self.authz.audit(actor, "version-replay", obj["new_version_key"], "新记录", {"replay_of": obj["version_key"]})
        self.monitor.record("model-accuracy", f"版本重放：{obj['new_version_key']}")
        return {
            "version_key": obj["new_version_key"],
            "replay_of": obj["version_key"],
            "four_versions": normalize_version(record["version"]).as_dict(),
            "new_record": True,
            "history_overwritten": False,
            "note": "沿用历史四版本与同参数结果，产出新记录",
        }
