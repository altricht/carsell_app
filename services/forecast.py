"""BM-05 预测任务与结果服务（S-05、BUS-01/02、AC-BA-02~04、AC-BT-03/04/05/08）。

发起：口径/权限/参数校验 → 任务 ID → 四版本锁定 → 幂等复用。
执行：推理 → 层级协调 → 约束层 → 版本化一次性写入 → 审计 → 监控（顺序见 AC-BT-08）。
失败/重试期间不写任何结果；成功才可读完整结果（四要素齐备）。
重试节奏由调用方显式配置（BO-11 待确认），代码不内置次数/超时数值。
"""

from __future__ import annotations

from typing import Callable

from contracts.errors import QUALITY_BLOCKED, BackendError, TASK_FAILED, VALIDATION_ERROR, TaskView
from contracts.normalize import VERSION_UNCONFIGURED, normalize_task_state, require_four_elements
from governance.authz_audit import AuthzAudit, require_params
from governance.observability import Observability
from ingest.quality_gate import QualityGate
from models.reconcile_constraints import ConstraintLayer
from models.training_backtest import TrainingBacktest
from services.master_config import UNFILLED_CONFIG_KEYS, MasterConfigService
from store.domains import DomainStore

# DRD 6.1 主口径周期（语义标签，非量化阈值）
HORIZONS = ("1m", "3m", "6m", "12m")
LEVELS = ("集团", "品牌", "车系", "车型款", "全国", "大区", "省", "城市")


class ForecastService:
    def __init__(
        self,
        store: DomainStore,
        authz: AuthzAudit,
        monitor: Observability,
        master: MasterConfigService,
        training: TrainingBacktest,
        constraints: ConstraintLayer,
        clock: Callable[[], str],
        quality: QualityGate | None = None,
    ) -> None:
        self.store = store
        self.authz = authz
        self.monitor = monitor
        self.master = master
        self.training = training
        self.constraints = constraints
        self.clock = clock
        self.quality = quality

    # ---------- 四版本锁定 ----------
    def lock_versions(self, params: dict) -> dict:
        if self.quality is None:
            raise BackendError(QUALITY_BLOCKED, "质量门禁未注入，fail-closed 拒绝四版本锁定")
        facts = [row for row in self.store.facts() if row.get("measure_type") == params.get("measure_type")]
        data_version = params.get("data_version") or (facts[-1]["data_version"] if facts else None)
        if data_version:
            self.quality.assert_data_version(data_version)  # 未过门禁且无有效豁免的数据版本不进入锁定
        features = self.store.list("features")
        feature_version = params.get("feature_version") or (features[-1]["version"] if features else None)
        approved = self.training.approved_model_version()
        requested_model = params.get("model_version")
        if requested_model is not None and requested_model != approved:
            raise BackendError(VALIDATION_ERROR, f"模型版本未经上线审批，不允许四版本锁定：{requested_model}")
        model_version = approved
        params_snapshot = {
            "horizon": params.get("horizon"),
            "level": params.get("level"),
            "region": params.get("region"),
            "brand": params.get("brand"),
            "scenario": params.get("scenario"),
            "seed": params.get("seed"),
            "config_states": {key: self.master.get_config(key)["status"] for key in UNFILLED_CONFIG_KEYS},
        }
        versions = {
            "data_version": data_version,
            "feature_version": feature_version,
            "model_version": model_version,
            "params_snapshot": params_snapshot,
            "operator": params.get("operator"),
            "time": self.clock(),
        }
        if not all(versions[key] for key in ("data_version", "feature_version", "model_version")):
            raise BackendError(VALIDATION_ERROR, VERSION_UNCONFIGURED + "：数据/特征/模型版本未就绪，不猜测版本")
        return versions

    # ---------- 预测发起（forecast.start） ----------
    def start(self, params: dict, actor=None) -> dict:
        obj = require_params(params, "measure_type", "level", "horizon", "region", "brand")
        measure = self.master.assert_measure(obj["measure_type"])
        if obj["horizon"] not in HORIZONS:
            raise BackendError(VALIDATION_ERROR, f"未识别的预测周期：{obj['horizon']}")
        versions = self.lock_versions(obj)
        canonical = {
            "measure_type": measure,
            "level": obj["level"],
            "horizon": obj["horizon"],
            "region": obj["region"],
            "brand": obj["brand"],
            "scenario": obj.get("scenario"),
            "assumptions": obj.get("assumptions"),
            "versions": {key: versions[key] for key in ("data_version", "feature_version", "model_version")},
            "params_snapshot": versions["params_snapshot"],
        }
        def create_all():
            # 幂等预留 + 任务/版本创建 + 审计在同一事务边界，失败整体回滚（AC-BT-04、BR-06）
            idem, created = self.store.reserve("task", canonical)
            task_id = idem["key"]
            if not created:
                existing = self.store.get("tasks", task_id)
                if existing is not None:
                    return {
                        "task_id": task_id,
                        "state": existing["state"],
                        "reused": True,
                        "four_versions": existing["versions"],
                    }
                # 幽灵幂等记录：不伪造「待执行」，作废后在同一事务内重建
                self.store.release("task", canonical)
                self.store.reserve("task", canonical)
            record = self.store.set_state(
                "task", "tasks", task_id, "待执行",
                task_id=task_id, measure_type=measure, level=obj["level"], horizon=obj["horizon"],
                region=obj["region"], brand=obj["brand"], scenario=obj.get("scenario"),
                assumptions=obj.get("assumptions"), versions=versions,
                operator=actor.name if actor else None, time=self.clock(), trace=[], result_version=None,
            )
            self.store.set_state("version", "versions", task_id, "已生成")
            self.authz.audit(actor, "forecast-start", task_id, "待执行", {"four_versions": list(versions.keys())})
            return {"task_id": task_id, "state": record["state"], "reused": False, "four_versions": versions}

        return self.store.atomic(create_all)

    # ---------- 状态查询（task.refresh） ----------
    def status(self, params: dict | None = None, actor=None) -> dict:
        task_id = require_params(params, "task_id")["task_id"]
        task = self.store.get("tasks", task_id)
        if task is None:
            raise BackendError(VALIDATION_ERROR, f"任务不存在：{task_id}")
        view = TaskView(task_id, normalize_task_state(task.get("state")), task.get("state") in ("失败", "失败告警"), task.get("state") == "成功", task.get("failure_reason"))
        result = view.as_dict()
        result["result_version"] = task.get("result_version")
        result["retries"] = task.get("retry_count") or 0
        return result

    # ---------- 执行（机制入口，不由前端语义动作直接触发） ----------
    def run(self, task_id: str, actor=None, params: dict | None = None) -> dict:
        """按调用方给出的 attempts 执行；每次失败都不写结果，最终失败产生失败告警。"""
        obj = params or {}
        attempts = list(obj.get("attempts") or [{}])
        task = self.store.get("tasks", task_id)
        if task is None:
            raise BackendError(VALIDATION_ERROR, f"任务不存在：{task_id}")
        log: list[dict] = []
        for index, attempt in enumerate(attempts):
            state = self.store.get("tasks", task_id)["state"]
            if state == "成功":
                break
            if state in ("失败", "失败告警"):
                self.store.transition("task", "tasks", task_id, "待执行")
                current = self.store.get("tasks", task_id)
                current["retry_count"] = (current.get("retry_count") or 0) + 1
                self.store.put("tasks", task_id, current)
                self.monitor.record("failure-rate", f"任务自动重试：{task_id}")
            self.store.transition("task", "tasks", task_id, "运行中")
            try:
                outcome = self._attempt(task_id, actor, attempt)
                log.append({"attempt": attempt.get("label"), "result": "成功", "version": outcome["version_key"]})
                return {"task_id": task_id, "state": "成功", "result_version": outcome["version_key"], "attempts": log}
            except Exception as exc:
                self.store.transition("task", "tasks", task_id, "失败")
                current = self.store.get("tasks", task_id)
                current["failure_reason"] = str(exc)
                self.store.put("tasks", task_id, current)
                self.monitor.alert("failure-rate", f"任务失败：{task_id}；{exc}")
                self.authz.audit(actor, "task-state-change", task_id, "失败", {"reason": str(exc)})
                log.append({"attempt": attempt.get("label"), "result": "失败", "reason": str(exc)})
        # 最终失败：状态与原因可查询，重试期间无半成品数值
        self.store.transition("task", "tasks", task_id, "失败告警")
        self.monitor.alert("failure-rate", f"任务最终失败告警：{task_id}")
        self.authz.audit(actor, "task-state-change", task_id, "失败告警")
        return {"task_id": task_id, "state": "失败告警", "result_version": None, "attempts": log}

    def _attempt(self, task_id: str, actor, attempt: dict) -> dict:
        task = self.store.get("tasks", task_id)
        fail_at = attempt.get("fail_at")
        if fail_at == "inference":
            raise RuntimeError("机制夹具模拟：推理阶段失败")
        gate = self.quality.assert_data_version(task["versions"]["data_version"])
        history = [
            row["volume"]
            for row in self.store.facts(task["versions"]["data_version"])
            if row.get("measure_type") == task["measure_type"] and isinstance(row.get("volume"), (int, float))
        ]
        predicted = self.training.predict(history, {"measure_type": task["measure_type"]})
        if fail_at == "reconcile":
            raise RuntimeError("机制夹具模拟：层级协调阶段失败")
        values = {
            "point": predicted["point"],
            **(predicted["interval"] or {}),
        }
        context = {
            "capacity_limit": attempt.get("capacity_limit"),
            "hierarchy_tolerance": self.master.judgement("hierarchy_consistency_tolerance")["value"],
            "items": [{"measure_type": task["measure_type"]}],
        }
        if "children" in attempt:
            values["children"] = list(attempt["children"])
            values["parent"] = attempt.get("parent")
        # 顺序：协调（对原始 values）→ 约束层 → 四要素 → 版本化一次性写入 → 审计 → 监控
        # trace 由真实调用逐项追加，不复制常量（AC-BT-08、BR-03）
        trace: list[str] = []
        reconciled = self.constraints.reconciler.reconcile(values, context)
        trace.append("层级协调")
        constraint = self.constraints.apply({"values": values}, {**context, "reconciled": reconciled})
        trace.append("约束层")
        if fail_at == "constraints":
            raise RuntimeError("机制夹具模拟：约束层阶段失败")
        if constraint["violations"]:
            raise BackendError(TASK_FAILED, "约束层拒绝写入：" + "；".join(constraint["violations"]))
        version_key = attempt.get("version_key") or f"result:{task_id}"
        result = {
            "task_id": task_id,
            "version_key": version_key,
            "measure_type": task["measure_type"],
            "level": task["level"],
            "horizon": task["horizon"],
            "region": task["region"],
            "brand": task["brand"],
            "point": constraint["values"].get("point"),
            "interval": {
                "p10": constraint["values"].get("p10"),
                "p50": constraint["values"].get("p50"),
                "p90": constraint["values"].get("p90"),
            },
            "assumptions": task.get("assumptions"),
            "version": {**task["versions"], "active_pointer": version_key, "operator": task.get("operator"), "time": self.clock()},
            "constraint_applied": constraint["applied"],
            "reconciler": constraint["reconciler"],
            "gate": gate["gate"],
            "gate_batch_id": gate["batch_id"],
            "time": self.clock(),
        }
        require_four_elements(result)  # 四要素不齐备不允许进入写入事务

        def write_all():
            trace.append("版本化一次性写入")
            if fail_at == "write":
                raise RuntimeError("机制夹具模拟：写入阶段失败（事务整体回滚）")
            self.store.set_active_pointer("results", version_key)
            self.store.transition("task", "tasks", task_id, "成功")
            record = self.store.get("tasks", task_id)
            record["result_version"] = version_key
            self.store.put("tasks", task_id, record)
            self.store.append_versioned("results", {**result, "trace": list(trace)}, version_key)
            result_index = len(self.store.read("results")) - 1
            self.authz.audit(actor, "result-write", version_key, "成功", {"task_id": task_id, "trace": list(trace)})
            trace.append("审计")
            self.monitor.record("api-latency", f"结果写入：{version_key}")
            trace.append("监控")
            # 同一事务内把真实执行序列补齐到结果记录与任务记录（不改数值）
            self.store.annotate_log("results", result_index, {"trace": list(trace)})
            record = self.store.get("tasks", task_id)
            record["trace"] = list(trace)
            self.store.put("tasks", task_id, record)

        self.store.atomic(write_all)
        return {"version_key": version_key}

    # ---------- 结果查询（results.query / results.level） ----------
    def _result_record(self, params: dict) -> dict:
        task_id = require_params(params, "task_id")["task_id"]
        self.store.require_success(task_id)  # 运行中/失败/重试期间不返回半成品数值
        version_key = params.get("version") or self.store.get("tasks", task_id).get("result_version")
        rows = [row for row in self.store.read("results") if row.get("task_id") == task_id and (version_key is None or row.get("version_key") == version_key)]
        if not rows:
            raise BackendError(TASK_FAILED, "任务状态成功但无完整结果记录，不返回部分结果")
        if params.get("measure_type"):
            wanted = self.master.assert_measure(params["measure_type"])
            if wanted != rows[0]["measure_type"]:
                from contracts.errors import MEASURE_CONFLICT
                raise BackendError(MEASURE_CONFLICT, "查询口径与结果口径不一致，被拒绝")
        return rows[-1]

    def results_query(self, params: dict | None = None, actor=None) -> dict:
        record = self._result_record(params or {})
        view = require_four_elements(record)
        return {"status": "完整结果", "result": view.as_dict(), "version_key": record["version_key"], "trace": record.get("trace")}

    def level_query(self, params: dict | None = None, actor=None) -> dict:
        obj = params or {}
        record = self._result_record(obj)
        view = require_four_elements(record)
        items = [{"measure_type": record["measure_type"], "level": record["level"], "point": record["point"]}]
        self.master.assert_same_measure(items)
        return {"status": "完整结果", "level": obj.get("level", record["level"]), "four_elements": view.four_elements, "items": items}
