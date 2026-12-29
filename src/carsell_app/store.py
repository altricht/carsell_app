"""最小数据对象与进程内存储载体（BSC-01/02/04/10/14、design.md 2.3）。

**实现层载体声明**：进程内字典只承载本次最小实现所需的不变式（粒度主键唯一、
幂等键去重、隔离区、四版本快照、审计与监控计数）；**不是数据库 / 调度器 / 存储
选型冻结**（BIV-09、AD-1、OD-01、BDO-01），也不固化任何业务数值或阈值。
"""

from datetime import datetime, timezone

GRAIN_FIELDS = ("date", "model_sku_id", "region_code", "channel_type", "measure_type")

# 四类质量规则 + 一致性（requirement.md 4.2；阈值待 O3 / S3）
QUALITY_RULES = ("完整性", "唯一性", "一致性", "及时性", "异常检测")

VERSION_KINDS = ("data", "feature", "model", "param")


def grain_key(record):
    """事实表粒度主键：日期 × 车型款 × 区域 × 渠道类型 × 口径（BR-17、4.1）。"""
    return tuple(str(record.get(field, "")) for field in GRAIN_FIELDS)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self):
        self.facts = {}
        self.quarantine = {}
        self.exemptions = []
        self.quality_reports = {}
        self.ingestion_tasks = {}
        self.ingestion_idempotency = {}
        self.prediction_tasks = {}
        self.prediction_idempotency = {}
        self.results = {}
        self.versions = {}
        self.version_slots = {kind: None for kind in VERSION_KINDS}
        self.scenarios = {}
        self.features = {}
        self.backfills = {}
        self.audit = []
        self.config_items = {}
        self.monitor = {
            "ingestion_tasks": 0,
            "quality_gate_failed": 0,
            "quarantined_records": 0,
            "prediction_tasks": 0,
            "prediction_failed": 0,
            "permission_checks": 0,
            "permission_denials": 0,
            "retries": 0,
            "backfills": 0,
            "exports_blocked": 0,
        }
        self._counter = 0

    def next_id(self, prefix):
        self._counter += 1
        return f"{prefix}-{self._counter:06d}"

    def register_version(self, kind, operator, payload=None, assumptions=None, seed=None):
        """向 MD-09 登记四版本快照（BR-07、4.3）；结果按版本存储、不覆盖写。"""
        if kind not in VERSION_KINDS:
            raise ValueError(f"版本种类必须为四版本之一：{kind!r}")
        version_id = self.next_id("ver")
        self.version_slots[kind] = version_id
        snapshot = {
            "version_id": version_id,
            "kind": kind,
            "sm02": "draft",
            "version_ids": dict(self.version_slots),
            "seed": seed,
            "operator": operator,
            "generated_at": now(),
            "assumptions": assumptions,
            "task_id": (payload or {}).get("task_id"),
            "payload": payload or {},
            "trajectory": ["draft"],
        }
        self.versions[version_id] = snapshot
        return snapshot

    def four_versions_complete(self):
        return all(self.version_slots[kind] for kind in VERSION_KINDS)
