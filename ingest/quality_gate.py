"""BM-15 五类质量规则、质量报告、门禁结论与豁免闭环（S-01、HB-7、AC-BD-04/05）。

唯一合法旁路为「已登记有效豁免」：显式鉴权、限定期限/批次/字段、留痕、可撤销、过期失效。
最终角色与期限数值待 DO-10/BO-10；及时性 SLA 数值待 O3/S3/S4，未回填时只给
「数值判定未启用」，不产生数值达标结论。
"""

from __future__ import annotations

from typing import Callable

from contracts.errors import JUDGEMENT_DISABLED, BackendError, PERMISSION_DENIED, QUALITY_BLOCKED, VALIDATION_ERROR
from contracts.normalize import check_measure_consistency, parse_moment
from governance.authz_audit import AuthzAudit, require_params
from governance.observability import Observability
from store.domains import FACT_GRAIN, FACT_REQUIRED, DomainStore

QUALITY_RULES = ("完整性", "唯一性", "一致性", "及时性", "异常检测")
REGION_LEVELS = ("全国", "大区", "省", "城市")


class QualityGate:
    def __init__(
        self,
        store: DomainStore,
        authz: AuthzAudit,
        monitor: Observability,
        clock: Callable[[], str],
    ) -> None:
        self.store = store
        self.authz = authz
        self.monitor = monitor
        self.clock = clock

    # ---------- 五类规则 ----------
    def check_completeness(self, facts: list[dict]) -> dict:
        issues = []
        for index, fact in enumerate(facts):
            for field in FACT_REQUIRED + FACT_GRAIN:
                if fact.get(field) in (None, ""):
                    issues.append(f"第 {index} 条缺 {field}")
        return {"rule": "完整性", "status": "不通过" if issues else "通过", "issues": issues}

    def check_uniqueness(self, facts: list[dict]) -> dict:
        seen: set[str] = set()
        issues = []
        for index, fact in enumerate(facts):
            try:
                key = self.store.grain_key(fact)
            except BackendError:
                continue  # 完整性规则负责报告粒度缺失
            if key in seen:
                issues.append(f"第 {index} 条粒度主键重复：{key}")
            seen.add(key)
        return {"rule": "唯一性", "status": "不通过" if issues else "通过", "issues": issues}

    def check_consistency(self, facts: list[dict], declared_measure: str | None) -> dict:
        issues = []
        consistency = check_measure_consistency(facts)
        if not consistency["ok"]:
            issues.append(consistency["message"])
        if declared_measure:
            for index, fact in enumerate(facts):
                if fact.get("measure_type") != declared_measure:
                    issues.append(f"第 {index} 条口径与数据源声明不一致")
        for index, fact in enumerate(facts):
            level = fact.get("region_level")
            if level is not None and level not in REGION_LEVELS:
                issues.append(f"第 {index} 条区域层级未识别：{level}")
        return {"rule": "一致性", "status": "不通过" if issues else "通过", "issues": issues}

    def check_timeliness(self, facts: list[dict]) -> dict:
        """结构性检查必做；数值 SLA 判定未回填时只给「数值判定未启用」。"""
        issues = [f"第 {i} 条缺 etl_time" for i, fact in enumerate(facts) if not fact.get("etl_time")]
        if issues:
            return {"rule": "及时性", "status": "不通过", "issues": issues}
        declared = [fact.get("arrived_within_declared_window") for fact in facts]
        if any(value is None for value in declared):
            return {
                "rule": "及时性",
                "status": JUDGEMENT_DISABLED,
                "issues": [],
                "note": "及时性 SLA 数值待 O3/S3/S4 回填；仅记录到达时间，不启用数值判定",
            }
        bad = [i for i, value in enumerate(declared) if value is False]
        return {
            "rule": "及时性",
            "status": "不通过" if bad else "通过",
            "issues": [f"第 {i} 条未在声明到达窗口内" for i in bad],
        }

    def check_anomaly(self, facts: list[dict]) -> dict:
        issues = []
        for index, fact in enumerate(facts):
            volume = fact.get("volume")
            if not isinstance(volume, (int, float)) or isinstance(volume, bool):
                issues.append(f"第 {index} 条 volume 非数值")
                continue
            if volume < 0:
                issues.append(f"第 {index} 条负值")
            limit = fact.get("capacity_limit")
            if isinstance(limit, (int, float)) and volume > limit:
                issues.append(f"第 {index} 条超声明产能上限")
            ratio = fact.get("change_ratio")
            declared_limit = fact.get("change_limit")
            if isinstance(ratio, (int, float)) and isinstance(declared_limit, (int, float)) and abs(ratio) > declared_limit:
                issues.append(f"第 {index} 条超声明突变界")
        return {"rule": "异常检测", "status": "不通过" if issues else "通过", "issues": issues}

    def evaluate(self, batch_id: str, facts: list[dict], actor=None, declared_measure: str | None = None) -> dict:
        results = [
            self.check_completeness(facts),
            self.check_uniqueness(facts),
            self.check_consistency(facts, declared_measure),
            self.check_timeliness(facts),
            self.check_anomaly(facts),
        ]
        passed = all(row["status"] != "不通过" for row in results)
        for row in results:
            if row["status"] == "不通过":
                self.monitor.alert("ingest-task", f"质量规则未通过：{batch_id}/{row['rule']}")
        report = {
            "report_id": f"qr:{batch_id}",
            "batch_id": batch_id,
            "rules": [row["rule"] for row in results],
            "results": results,
            "passed": passed,
            "gate": "通过" if passed else "待判定",
            "time": self.clock(),
            "note": "机制性质量报告；及时性 SLA 数值待回填，报告不做阈值达标结论",
        }
        self.store.append("quality_reports", report)
        self.authz.audit(actor, "quality-report", batch_id, "通过" if passed else "不通过", {"report_id": report["report_id"]})
        return report

    def decide(self, report: dict, exemption_id: str | None = None) -> dict:
        if report["passed"]:
            return {"passed": True, "gate": "通过", "exemption": None, "judgement": "机制性门禁通过"}
        exemption = self.active_exemption(exemption_id, report["batch_id"])
        if exemption is not None:
            return {"passed": False, "gate": "有效豁免放行", "exemption": exemption["exemption_id"], "judgement": "已登记有效豁免，另行标注"}
        batch = self.store.get("batches", report["batch_id"])
        if batch and batch.get("state") == "质量校验":
            self.store.transition("batch", "batches", report["batch_id"], "不通过")
        self.store.append("quality_gates", {"batch_id": report["batch_id"], "gate": "不通过", "time": self.clock()})
        self.monitor.alert("ingest-task", f"质量门禁拒绝取数：{report['batch_id']}")
        raise BackendError(QUALITY_BLOCKED, f"质量门禁未通过且无有效豁免：{report['batch_id']}；脏数据不入模")

    # ---------- 预测/训练取数前的门禁复核（HB-7、AC-BD-04） ----------
    def assert_data_version(self, data_version: str | None) -> dict:
        """数据版本必须关联「已通过门禁」或「有效豁免放行」的批次，否则拒绝取数。

        门禁结论以 B4 的 `batches`/`quality_gates`/`facts` 记录为准，不信任调用方
        声明；豁免批次还要复核豁免登记未撤销、未过期且留痕（唯一合法旁路）。
        """
        if not data_version:
            raise BackendError(QUALITY_BLOCKED, "数据版本未就绪，拒绝预测/训练取数")
        batch_ids = {
            row.get("batch_id")
            for row in self.store.read("facts")
            if row.get("data_version") == data_version and row.get("batch_id")
        }
        gates = self.store.read("quality_gates")
        exemptions = self.store.list("exemptions")
        for batch_id in sorted(str(bid) for bid in batch_ids):
            batch = self.store.get("batches", batch_id)
            if batch is None or batch.get("state") in (None, "不通过", "接入中", "质量校验"):
                continue
            passing = [
                gate for gate in gates
                if gate.get("batch_id") == batch_id
                and gate.get("data_version") == data_version
                and gate.get("gate") in ("通过", "有效豁免放行")
            ]
            if not passing:
                continue
            if batch.get("state") == "已登记豁免":
                valid = any(
                    row.get("batch_id") == batch_id
                    and self.active_exemption(row.get("exemption_id"), batch_id) is not None
                    for row in exemptions
                )
                if not valid:
                    continue
            self.store.append("quality_gate_checks", {
                "data_version": data_version, "batch_id": batch_id,
                "gate": passing[-1]["gate"], "time": self.clock(),
                "note": "预测/训练取数前门禁复核（机制留痕，非数值判定）",
            })
            return {"data_version": data_version, "batch_id": batch_id, "gate": passing[-1]["gate"]}
        raise BackendError(QUALITY_BLOCKED, f"数据版本 {data_version} 未通过质量门禁且无有效豁免，拒绝预测/训练取数")

    # ---------- 质量报告查询（results.quality-report） ----------
    def report(self, params: dict | None = None, actor=None) -> list[dict]:
        wanted = (params or {}).get("batch_id")
        rows = self.store.read("quality_reports")
        return [row for row in rows if wanted is None or row.get("batch_id") == wanted]

    # ---------- 豁免闭环 ----------
    def register_exemption(self, params: dict, actor=None) -> dict:
        obj = require_params(params, "exemption_id", "batch_id", "fields", "expires_at")
        if actor is None or not actor.sensitive:
            self.authz.audit(actor, "exemption-denied", obj["exemption_id"], "拒绝", {"reason": "高敏操作需显式授权"})
            raise BackendError(PERMISSION_DENIED, "质量豁免登记为高敏操作，需显式授权")
        record = {
            "exemption_id": obj["exemption_id"],
            "batch_id": obj["batch_id"],
            "fields": list(obj["fields"]),
            "expires_at": obj["expires_at"],
            "operator": actor.name,
            "time": self.clock(),
            "revoked": False,
        }
        self.store.put("exemptions", obj["exemption_id"], record)
        self.authz.audit(actor, "exemption-register", obj["exemption_id"], "登记", {"batch_id": obj["batch_id"], "expires_at": obj["expires_at"]})
        return record

    def revoke_exemption(self, params: dict, actor=None) -> dict:
        obj = require_params(params, "exemption_id")
        if actor is None or not actor.sensitive:
            self.authz.audit(actor, "exemption-denied", obj["exemption_id"], "拒绝", {"reason": "高敏操作需显式授权"})
            raise BackendError(PERMISSION_DENIED, "质量豁免撤销为高敏操作，需显式授权")
        record = self.store.get("exemptions", obj["exemption_id"])
        if record is None:
            raise BackendError(VALIDATION_ERROR, f"豁免登记不存在：{obj['exemption_id']}")
        record["revoked"] = True
        self.store.put("exemptions", obj["exemption_id"], record)
        self.authz.audit(actor, "exemption-revoke", obj["exemption_id"], "撤销")
        return record

    def active_exemption(self, exemption_id: str | None, batch_id: str) -> dict | None:
        """过期自动失效、撤销后门禁恢复；未留痕豁免一律不视为有效。"""
        if not exemption_id:
            return None
        record = self.store.get("exemptions", exemption_id)
        if record is None or record.get("revoked") or record.get("batch_id") != batch_id:
            return None
        expiry, now = parse_moment(record.get("expires_at")), parse_moment(self.clock())
        if expiry is None or now is None or expiry <= now:
            return None
        if not record.get("operator") or not record.get("time") or not record.get("fields"):
            return None
        if not any(row.get("event") == "exemption-register" and row.get("object") == exemption_id for row in self.store.read("audit")):
            return None
        return record
