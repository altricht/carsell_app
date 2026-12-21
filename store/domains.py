"""BM-16 对象域统一仓储语义、事实强制、版本追加、状态机、幂等与事务边界。

物理设计/DDL/索引/分区属 BO-1/O8 待确认；本模块只固定**语义与行为**。
幂等记录形态、终态命名与并发策略属 DO-3/BO-3 待确认，这里的指纹/表形态是
可替换的内部机制实现，不对外宣称幂等键口径定稿。
"""

from __future__ import annotations

import hashlib
import json
from typing import Callable

from contracts.errors import BackendError, TASK_FAILED, VALIDATION_ERROR
from contracts.normalize import CONFIG_STATES, TASK_STATES, validate_measure
from store.adapters import InMemoryStorageAdapter, StorageAdapter

# D-01 ~ D-07 语义落位（3.3）；不表现为已定表结构
DOMAINS = {
    "D-01": {"name": "口径字典", "objects": ("measures", "conversion_rules"), "rule": "六类口径与标签；换算规则双签前不启用"},
    "D-02": {"name": "车型主数据", "objects": ("master_data",), "rule": "谱系/生命周期/动力/价格带/区域映射；版本与生效区间"},
    "D-03": {"name": "明细事实", "objects": ("facts", "fact_grain"), "rule": "强制 measure_type，携带 data_version/etl_time，粒度主键唯一"},
    "D-04": {"name": "特征库", "objects": ("features", "feature_drift"), "rule": "元数据/版本/白名单状态/离线在线一致"},
    "D-05": {"name": "模型与结果库", "objects": ("models", "experiments", "backtest_reports", "results", "scenarios", "deviations", "alerts"), "rule": "按版本追加，冻结后不可覆盖写"},
    "D-06": {"name": "配置与审计", "objects": ("configs", "audit", "exemptions"), "rule": "三元组 + 全审计 + 豁免登记"},
    "D-07": {"name": "批次与质量报告", "objects": ("batches", "quality_reports", "quality_gates"), "rule": "批次幂等、五类规则结果与门禁结论"},
}

# 7 类状态机（5.5）；终态命名待 DO-3/BO-3，此处只固定流转机制
STATE_MACHINES = {
    "task": {
        "待执行": {"运行中", "失败"},
        "运行中": {"成功", "失败", "待执行"},
        "失败": {"待执行", TASK_STATES[4]},
        TASK_STATES[4]: {"待执行"},
        "成功": set(),
    },
    "version": {
        "已生成": {"已冻结", "可对比", "可回滚", "可重放"},
        "已冻结": {"可对比", "可回滚", "可重放"},
        "可对比": {"已冻结"},
        "可回滚": {"已冻结"},
        "可重放": {"已冻结"},
    },
    "scenario": {
        "草稿": {"已命名保存", "已删除/失效"},
        "已命名保存": {"可对比", "已删除/失效"},
        "可对比": {"已删除/失效"},
        "已删除/失效": set(),
    },
    "alert": {
        "未触发": {"已触发"},
        "已触发": {"已确认", "已解除/关闭"},
        "已确认": {"已解除/关闭"},
        "已解除/关闭": set(),
    },
    "batch": {
        "接入中": {"质量校验"},
        "质量校验": {"通过", "不通过", "已登记豁免"},
        "不通过": {"已登记豁免", "质量校验"},  # 失败重跑：登记有效豁免后同批次可重跑（AC-BT-02）
        "通过": set(),
        "已登记豁免": set(),
    },
    "model": {
        "已注册": {"审批通过"},
        "审批通过": {"可上线"},
        "可上线": set(),
    },
    "config": {
        CONFIG_STATES[0]: {CONFIG_STATES[1]},
        CONFIG_STATES[1]: {CONFIG_STATES[2]},
        CONFIG_STATES[2]: set(),
    },
}

# 事实粒度（DRD 4.2）：日期(月/周) × 车型款 × 区域 × 渠道类型 × 口径
FACT_GRAIN = ("period", "variant_id", "region", "channel_type", "measure_type")
FACT_REQUIRED = ("measure_type", "data_version", "etl_time", "volume")


def stable_fingerprint(payload: object) -> str:
    """内部机制级稳定指纹；外部幂等键口径仍待 DO-3/BO-3 关闭。"""
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class DomainStore:
    """B4 对外统一仓储语义；只依赖可替换 adapter 与注入的指纹函数。"""

    def __init__(
        self,
        adapter: StorageAdapter | None = None,
        fingerprint: Callable[[object], str] | None = None,
    ) -> None:
        self.adapter = adapter or InMemoryStorageAdapter()
        self.fingerprint = fingerprint or stable_fingerprint

    # ---------- 对象域与基础读写 ----------
    def describe_domains(self) -> dict:
        return {key: dict(value) for key, value in DOMAINS.items()}

    def put(self, table: str, key: str, record: dict) -> dict:
        return self.adapter.put(table, key, record)

    def get(self, table: str, key: str) -> dict | None:
        return self.adapter.get(table, key)

    def list(self, table: str) -> list[dict]:
        return self.adapter.list(table)

    def append(self, log: str, record: dict) -> int:
        return self.adapter.append(log, record)

    def read(self, log: str) -> list[dict]:
        return self.adapter.read_log(log)

    def annotate_log(self, log: str, index: int, patch: dict) -> dict:
        """事务内补齐追加记录的机制留痕（如真实执行 trace），不改变业务数值。"""
        return self.adapter.patch_log_entry(log, index, patch)

    def atomic(self, fn: Callable[[], object]) -> object:
        """结果与状态、审计在同一事务边界一次性写入；失败整体恢复（AC-BT-04）。"""
        with self.adapter.transaction():
            return fn()

    # ---------- 事实强制（D-03） ----------
    def grain_key(self, fact: dict) -> str:
        missing = [field for field in FACT_GRAIN if not fact.get(field)]
        if missing:
            raise BackendError(VALIDATION_ERROR, f"事实粒度字段缺失：{'、'.join(missing)}")
        return "|".join(str(fact[field]) for field in FACT_GRAIN)

    def put_fact(self, fact: dict) -> dict:
        """强制 measure_type / data_version / etl_time 与粒度主键唯一（AC-BD-03）。"""
        missing = [field for field in FACT_REQUIRED if fact.get(field) in (None, "")]
        if missing:
            raise BackendError(VALIDATION_ERROR, f"事实必填字段缺失：{'、'.join(missing)}")
        measure = validate_measure(fact["measure_type"])
        key = self.grain_key(fact)
        if self.get("fact_grain", key) is not None:
            raise BackendError(VALIDATION_ERROR, f"事实粒度主键重复：{key}")
        record = dict(fact)
        record["measure_type"] = measure
        record["grain_key"] = key
        self.put("fact_grain", key, {"grain_key": key, "data_version": record["data_version"]})
        self.append("facts", record)
        return record

    def facts(self, data_version: str | None = None) -> list[dict]:
        rows = self.read("facts")
        return [row for row in rows if data_version is None or row.get("data_version") == data_version]

    # ---------- 7 类状态机 ----------
    def transition(self, machine: str, table: str, key: str, to_state: str, field: str = "state") -> dict:
        allowed = STATE_MACHINES.get(machine)
        if allowed is None:
            raise BackendError(VALIDATION_ERROR, f"未知状态机：{machine}")
        record = self.get(table, key)
        if record is None:
            raise BackendError(VALIDATION_ERROR, f"状态对象不存在：{table}/{key}")
        current = record.get(field)
        if to_state not in allowed.get(current, set()):
            raise BackendError(VALIDATION_ERROR, f"非法状态流转：{machine} {current} → {to_state}")
        record[field] = to_state
        self.put(table, key, record)
        self.append("state_changes", {"machine": machine, "table": table, "key": key, "from": current, "to": to_state})
        return record

    def set_state(self, machine: str, table: str, record_key: str, to_state: str, **extra) -> dict:
        """创建/直接设置状态（初始态），仍校验状态值属于该状态机。"""
        if to_state not in STATE_MACHINES[machine]:
            raise BackendError(VALIDATION_ERROR, f"未知状态：{machine}/{to_state}")
        record = self.get(table, record_key) or {"key": record_key}
        record.update(extra)
        record["state"] = to_state
        return self.put(table, record_key, record)

    # ---------- 版本追加 / 生效指针 / 冻结 ----------
    def append_versioned(self, log: str, record: dict, version_key: str) -> dict:
        """按版本追加；冻结版本拒绝覆盖写（AC-BD-07、AC-BT-07）。"""
        if self.get("frozen_versions", f"{log}:{version_key}") is not None:
            raise BackendError(VALIDATION_ERROR, f"版本已冻结，拒绝覆盖写：{log}/{version_key}")
        self.append(log, record)
        return record

    def freeze_version(self, log: str, version_key: str) -> dict:
        return self.put("frozen_versions", f"{log}:{version_key}", {"log": log, "version_key": version_key})

    def is_frozen(self, log: str, version_key: str) -> bool:
        return self.get("frozen_versions", f"{log}:{version_key}") is not None

    def set_active_pointer(self, name: str, version_key: str) -> None:
        self.adapter.set_pointer(name, version_key)

    def active_pointer(self, name: str) -> object:
        return self.adapter.pointer(name)

    # ---------- 幂等记录（机制级；DO-3/BO-3 待确认） ----------
    def reserve(self, kind: str, payload: object) -> tuple[dict, bool]:
        """返回 (记录, 是否新建)；同入参复用已有记录，不产生重复记录。"""
        key = f"{kind}:{self.fingerprint(payload)}"
        existing = self.get("idempotency", key)
        if existing is not None:
            return existing, False
        record = {"key": key, "kind": kind, "payload": payload if isinstance(payload, dict) else {"value": payload}}
        self.put("idempotency", key, record)
        return record, True

    def release(self, kind: str, payload: object) -> None:
        """作废未完成的幂等预留，使失败重跑可重新执行门禁/创建任务（BR-05/06 补偿）。"""
        self.adapter.delete("idempotency", f"{kind}:{self.fingerprint(payload)}")

    # ---------- 失败与半成品保护 ----------
    def require_success(self, task_id: str) -> dict:
        task = self.get("tasks", task_id)
        if task is None:
            raise BackendError(VALIDATION_ERROR, f"任务不存在：{task_id}")
        if task.get("state") != "成功":
            raise BackendError(TASK_FAILED, f"任务尚未成功（{task.get('state')}）：不返回部分结果")
        return task
