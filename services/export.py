"""BM-09 报表导出/订阅与下游只读消费（S-10、AC-BS-10、AC-BA-09、HB-9）。

导出与结果查询共用同一组参数与 BM-02 四要素完整性单元；下游只读，V1.0 不回写业务系统。
导出格式、订阅通道与推送频率待 DO-4/BO-8，本模块只给语义载荷与可查询记录。
"""

from __future__ import annotations

from typing import Callable

from contracts.errors import BackendError, VALIDATION_ERROR
from contracts.normalize import require_four_elements
from governance.authz_audit import AuthzAudit, require_params
from store.domains import DomainStore


class ExportService:
    def __init__(self, store: DomainStore, authz: AuthzAudit, forecast, clock: Callable[[], str]) -> None:
        self.store = store
        self.authz = authz
        self.forecast = forecast
        self.clock = clock

    def request(self, params: dict, actor=None) -> dict:
        """与 results.query 同参、同源、同四要素（不另造数值）。"""
        obj = dict(params or {})
        query = self.forecast.results_query(obj, actor)
        record = self.forecast._result_record(obj)
        view = require_four_elements(record)
        export_id = f"export:{obj.get('task_id')}:{record['version_key']}"
        payload = {
            "export_id": export_id,
            "params": {key: obj.get(key) for key in ("task_id", "version", "measure_type", "level", "horizon", "region", "brand")},
            "status": "完整结果",
            "four_elements": view.four_elements,
            "point": view.point,
            "interval": view.interval.as_dict(),
            "format": None,
            "format_note": "导出格式待 DO-4/BO-8 关闭，当前仅提供语义载荷",
        }
        self.store.append("export_records", {**payload, "operator": actor.name if actor else None, "time": self.clock()})
        self.authz.audit(actor, "export-request", export_id, "记录", {"version_key": record["version_key"]})
        return {"payload": payload, "query_status": query["status"], "consistent_with_query": True}

    def subscription_configure(self, params: dict, actor=None) -> dict:
        obj = require_params(params, "subscription_id", "query_params")
        record = {
            "subscription_id": obj["subscription_id"],
            "query_params": dict(obj["query_params"]),
            "channel": None,
            "frequency": None,
            "note": "订阅通道与推送频率待 DO-4/BO-8 关闭；记录可查询",
            "operator": actor.name if actor else None,
            "time": self.clock(),
        }
        self.store.put("subscriptions", obj["subscription_id"], record)
        self.authz.audit(actor, "subscription-configure", obj["subscription_id"], "配置登记")
        return record

    def subscription_query(self, params: dict | None = None, actor=None) -> list[dict]:
        wanted = (params or {}).get("subscription_id")
        rows = self.store.list("subscriptions")
        return [row for row in rows if wanted is None or row.get("subscription_id") == wanted]

    def export_records(self) -> list[dict]:
        return self.store.read("export_records")

    # ---------- 下游系统集成（只读消费） ----------
    def downstream_read(self, params: dict, actor=None) -> dict:
        obj = dict(params or {})
        if obj.get("writeback"):
            raise BackendError(VALIDATION_ERROR, "V1.0 下游系统集成为只读消费，不回写业务系统")
        result = self.request(obj, actor)  # 与页面同参同四要素
        return {"mode": "read-only", **result}

    def downstream_writeback(self, params: dict | None = None, actor=None) -> None:
        """显式拒绝构造对下游业务系统的回写请求（AC-BA-09、HB-9）。"""
        self.authz.audit(actor, "downstream-writeback-rejected", "downstream", "拒绝")
        raise BackendError(VALIDATION_ERROR, "V1.0 下游系统集成为只读消费，不回写业务系统")
