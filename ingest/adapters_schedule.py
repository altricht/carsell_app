"""BM-14 配置化接入、可替换适配器、增量/全量、重试与断点续传、批次幂等。

新增数据源只需配置项 + 已注册适配器种类，无需改动代码（AC-BS-02）。
超时/重试次数/并发上限属 BO-11 待确认，重试节奏由调用方显式给出 `attempt_plan`，
代码不内置次数或超时数值。
"""

from __future__ import annotations

from typing import Callable

from contracts.errors import QUALITY_BLOCKED, BackendError, VALIDATION_ERROR
from governance.authz_audit import AuthzAudit, require_params
from governance.observability import Observability
from store.domains import DomainStore

INGEST_MODES = ("full", "incremental")


class SourceAdapter:
    """数据源适配器接口；实现只负责按配置与游标产出标准化前记录。"""

    kind = "base"

    def fetch(self, config: dict, cursor: object) -> list[dict]:  # pragma: no cover - 接口
        raise NotImplementedError


class RecordsAdapter(SourceAdapter):
    """配置内联记录（批量/API 形态的机制适配器）。"""

    kind = "records"

    def fetch(self, config: dict, cursor: object) -> list[dict]:
        rows = config.get("records") or []
        start = 0 if cursor is None else int(cursor) + 1
        return [
            {**dict(row), "_cursor": index}
            for index, row in enumerate(rows)
            if index >= start
        ]


class JsonLinesAdapter(SourceAdapter):
    """文件通道形态：配置中的 JSON 行文本，逐行解析，不落盘、不依赖外部服务。"""

    kind = "json-lines"

    def fetch(self, config: dict, cursor: object) -> list[dict]:
        import json

        start = 0 if cursor is None else int(cursor) + 1
        out: list[dict] = []
        for index, line in enumerate(config.get("lines") or []):
            if index < start or not str(line).strip():
                continue
            parsed = json.loads(str(line))
            if not isinstance(parsed, dict):
                raise BackendError(VALIDATION_ERROR, f"文件通道第 {index} 行不是对象")
            out.append({**parsed, "_cursor": index})
        return out


class AdapterRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, SourceAdapter] = {}
        for adapter in (RecordsAdapter(), JsonLinesAdapter()):
            self.register(adapter.kind, adapter)

    def register(self, kind: str, adapter: SourceAdapter) -> None:
        self._adapters[kind] = adapter

    def kinds(self) -> list[str]:
        return sorted(self._adapters)

    def resolve(self, kind: str) -> SourceAdapter:
        if kind not in self._adapters:
            raise BackendError(VALIDATION_ERROR, f"未注册的数据源适配器类型：{kind}")
        return self._adapters[kind]


class IngestScheduler:
    """采集任务：配置 → 批次幂等 → 五类门禁 → 事实写入 → 留痕/监控。"""

    def __init__(
        self,
        store: DomainStore,
        registry: AdapterRegistry,
        quality: "QualityGate",
        authz: AuthzAudit,
        monitor: Observability,
        clock: Callable[[], str],
    ) -> None:
        self.store = store
        self.registry = registry
        self.quality = quality
        self.authz = authz
        self.monitor = monitor
        self.clock = clock

    def configure_source(self, source_id: str, config: dict, actor=None) -> dict:
        require_params({"source_id": source_id}, "source_id")
        obj = require_params(config, "kind", "measure_type", "data_version")
        self.registry.resolve(obj["kind"])
        record = {"source_id": source_id, **obj}
        self.store.put("ingest_sources", source_id, record)
        self.authz.audit(actor, "source-config-change", source_id, "配置登记")
        self.monitor.record("ingest-task", f"数据源配置登记：{source_id}")
        return record

    def sources(self) -> list[dict]:
        return self.store.list("ingest_sources")

    def run_batch(self, params: dict, actor=None) -> dict:
        """返回批次语义结果；重复批次复用记录，不新增事实（AC-BT-02）。"""
        obj = require_params(params, "source_id", "batch_id")
        source = self.store.get("ingest_sources", obj["source_id"])
        if source is None:
            raise BackendError(VALIDATION_ERROR, f"数据源未配置：{obj['source_id']}")
        mode = obj.get("mode", "full")
        if mode not in INGEST_MODES:
            raise BackendError(VALIDATION_ERROR, f"未知接入模式：{mode}")
        idem_payload = {"source_id": obj["source_id"], "batch_id": obj["batch_id"]}
        idem, created = self.store.reserve("batch", idem_payload)
        if not created:
            existing = self.store.get("batches", obj["batch_id"])
            return {"batch_id": obj["batch_id"], "reused": True, "state": existing["state"] if existing else None, "facts_written": 0}

        current_batch = self.store.get("batches", obj["batch_id"])
        if current_batch is None:
            self.store.set_state("batch", "batches", obj["batch_id"], "接入中", source_id=obj["source_id"], mode=mode)
        elif current_batch["state"] == "不通过":
            # 门禁拒绝后已登记有效豁免：同批次失败重跑（AC-BT-02），不新增事实、不重复门禁结论
            self.store.transition("batch", "batches", obj["batch_id"], "质量校验")
        attempt_plan = list(obj.get("attempt_plan") or [None])  # 节奏由调用方配置，代码不内置次数
        cursor = None if mode == "full" else self.store.adapter.pointer(f"cursor:{obj['source_id']}")
        adapter = self.registry.resolve(source["kind"])
        rows: list[dict] = []
        failures: list[str] = []
        last_cursor: object = cursor
        for attempt in attempt_plan:
            try:
                rows = adapter.fetch(source, cursor)
                last_cursor = max([row.get("_cursor") for row in rows], default=cursor)
                self.monitor.record("ingest-task", f"采集尝试成功：{obj['batch_id']}", observed=attempt)
                break
            except Exception as exc:  # 失败不写事实；继续调用方给出的重试节奏
                failures.append(str(exc))
                self.monitor.alert("ingest-task", f"采集失败：{obj['batch_id']}；{exc}")
        else:
            self.store.transition("batch", "batches", obj["batch_id"], "质量校验")
            self.store.transition("batch", "batches", obj["batch_id"], "不通过")
            self.authz.audit(actor, "batch-failure", obj["batch_id"], "失败", {"attempts": failures})
            return {"batch_id": obj["batch_id"], "reused": False, "state": "不通过", "facts_written": 0, "failures": failures}

        facts = []
        for row in rows:
            fact = {key: value for key, value in row.items() if key != "_cursor"}
            fact.setdefault("measure_type", source["measure_type"])
            # 事实的数据版本必须与数据源声明一致，否则门禁结论会关联到错误的版本
            if fact.get("data_version") not in (None, source["data_version"]):
                raise BackendError(VALIDATION_ERROR, f"事实数据版本与数据源声明不一致：{fact['data_version']}")
            fact["data_version"] = source["data_version"]
            fact.setdefault("etl_time", self.clock())
            fact.setdefault("batch_id", obj["batch_id"])  # 事实可追溯到门禁批次（预测取数复核用）
            # 事实写入关联有效主数据版本；无有效版本拒绝（AC-BD-02）
            master = getattr(self, "master", None)
            variant = fact.get("variant_id")
            if master is not None and variant:
                if master.effective_version(variant, self.clock()) is None:
                    raise BackendError(VALIDATION_ERROR, f"车型款无有效主数据版本，拒绝事实写入：{variant}")
                history = master.history(variant)
                if history and history[-1].get("brand"):
                    fact.setdefault("brand", history[-1]["brand"])
            # 入向单行事实的行级范围 fail-closed 复核（区域/品牌不解析即拒绝）
            self.authz.authorize_row(actor, "data-ingest", {"region": fact.get("region"), "brand": fact.get("brand")})
            facts.append(fact)

        if self.store.get("batches", obj["batch_id"])["state"] == "接入中":
            self.store.transition("batch", "batches", obj["batch_id"], "质量校验")
        report = self.quality.evaluate(obj["batch_id"], facts, actor=actor, declared_measure=source["measure_type"])
        exemption_id = obj.get("exemption_id")
        try:
            decision = self.quality.decide(report, exemption_id)
        except BackendError as exc:
            if exc.category == QUALITY_BLOCKED:
                # 补偿：作废门禁前的幂等预留，使「登记有效豁免 → 同批次重跑」可用
                self.store.release("batch", idem_payload)
                self.monitor.alert("ingest-task", f"门禁拒绝，幂等预留已作废，可登记有效豁免后同批次重跑：{obj['batch_id']}")
            raise

        def write_all():
            target = "已登记豁免" if decision.get("exemption") else "通过"
            written = [self.store.put_fact(fact) for fact in facts]
            self.store.transition("batch", "batches", obj["batch_id"], target)
            self.store.append("quality_gates", {
                "batch_id": obj["batch_id"], **decision,
                "data_version": source["data_version"], "time": self.clock(),
            })
            if mode == "incremental":
                self.store.adapter.set_pointer(f"cursor:{obj['source_id']}", last_cursor)
            self.authz.audit(actor, "batch-ingest", obj["batch_id"], target, {"report_id": report["report_id"], "facts": len(written)})
            self.monitor.record("ingest-task", f"批次写入：{obj['batch_id']}", observed=len(written))
            return written

        try:
            written = self.store.atomic(write_all)
        except Exception as exc:
            # 事务整体恢复：不产生半成品事实；门禁结论与批次状态一并回退
            self.monitor.alert("ingest-task", f"批次写入失败并整体回滚：{obj['batch_id']}；{exc}")
            raise
        return {
            "batch_id": obj["batch_id"],
            "reused": False,
            "state": "已登记豁免" if decision.get("exemption") else "通过",
            "facts_written": len(written),
            "report_id": report["report_id"],
            "failures": failures,
        }
