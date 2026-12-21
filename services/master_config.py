"""BM-10 主数据、口径字典与配置三元组服务（S-02/S-09、AC-BD-01/02/08、AC-BG-03）。

六类口径标签与 DRD 4.3 一致；跨口径拒绝；换算规则未双签不可启用，不内置系数。
配置项仅暴露「值/来源/回填状态」+ 生效时间/操作人/审计；未回填 → 数值判定未启用。
"""

from __future__ import annotations

from typing import Callable

from contracts.errors import JUDGEMENT_DISABLED, BackendError, MEASURE_CONFLICT, VALIDATION_ERROR
from contracts.normalize import (
    CONFIG_STATES,
    EFFECTIVE_STATE,
    FILLED_STATE,
    MEASURE_TYPES,
    UNFILLED_STATE,
    check_measure_consistency,
    normalize_config,
    parse_moment,
    validate_measure,
)
from governance.authz_audit import AuthzAudit, require_params
from store.domains import DomainStore

MASTER_HIERARCHY = ("group", "brand", "series", "variant_id", "config_id")
MASTER_ATTRIBUTES = ("lifecycle_stage", "powertrain", "price_band", "region_mapping")

# 未回填配置项（语义键，无值、无来源、无系数；S7/S8 回填后经显式配置生效）
UNFILLED_CONFIG_KEYS = (
    "deviation_alert_threshold",
    "wape_improvement",
    "bias_tolerance",
    "interval_coverage_tolerance",
    "hierarchy_consistency_tolerance",
    "backtest_window",
    "quantified_sla",
    "retry_count",
    "concurrency_limit",
    "measure_conversion_coefficient",
)


class MasterConfigService:
    def __init__(self, store: DomainStore, authz: AuthzAudit, clock: Callable[[], str]) -> None:
        self.store = store
        self.authz = authz
        self.clock = clock
        for key in UNFILLED_CONFIG_KEYS:
            if self.store.get("configs", key) is None:
                self.store.set_state(
                    "config", "configs", key, UNFILLED_STATE,
                    key=key, value=None, source=None, effective_time=None, operator=None,
                    note="待 S1~S8/设计评审/人决策回填；本实现不内置建议数值",
                )
        for measure, label in MEASURE_TYPES.items():
            self.store.put("measures", measure, {"measure_type": measure, "label": label})
        self.store.put("conversion_rules", "status", {"status": "未双签", "enabled": False, "coefficient": None})

    # ---------- D-01 口径字典 ----------
    def measure_dictionary(self) -> dict:
        return {
            "measures": [
                {"measure_type": row["measure_type"], "label": row["label"]}
                for row in self.store.list("measures")
            ],
            "conversion": self.store.get("conversion_rules", "status"),
            "note": "六类口径与 DRD 4.3 一致；换算系数待 S1 双签回填，未回填前不启用",
        }

    def assert_measure(self, measure_type: object) -> str:
        return validate_measure(measure_type)

    def assert_same_measure(self, items: list[dict]) -> dict:
        result = check_measure_consistency(items)
        if not result["ok"]:
            raise BackendError(MEASURE_CONFLICT, result["message"])
        return result

    def enable_conversion(self, params: dict, actor=None) -> dict:
        obj = require_params(params, "source")
        if not obj.get("dual_signed"):
            raise BackendError(VALIDATION_ERROR, "换算规则须 S1 业务与数据双签后回填方可启用")
        record = {"status": "已双签登记", "enabled": False, "coefficient": None, "source": obj["source"]}
        self.store.put("conversion_rules", "status", record)
        self.authz.audit(actor, "conversion-rule-fill", "conversion_rules", "双签登记", {"source": obj["source"]})
        return record

    # ---------- D-02 车型主数据 ----------
    def put_variant(self, params: dict, actor=None) -> dict:
        obj = require_params(params, "variant_id", "version", "effective_from")
        missing = [field for field in MASTER_HIERARCHY if not obj.get(field)]
        if missing:
            raise BackendError(VALIDATION_ERROR, f"车型谱系字段缺失：{'、'.join(missing)}")
        record = {key: obj.get(key) for key in (*MASTER_HIERARCHY, *MASTER_ATTRIBUTES)}
        record.update(
            {
                "variant_id": obj["variant_id"],
                "version": obj["version"],
                "effective_from": obj["effective_from"],
                "effective_to": obj.get("effective_to"),
            }
        )
        self.store.append("master_data", record)
        self.authz.audit(actor, "master-data-change", obj["variant_id"], "登记", {"version": obj["version"]})
        return record

    def history(self, variant_id: str) -> list[dict]:
        return [row for row in self.store.read("master_data") if row.get("variant_id") == variant_id]

    def effective_version(self, variant_id: str, at_time: str | None = None) -> dict | None:
        moment = parse_moment(at_time if at_time is not None else self.clock())
        if moment is None:
            raise BackendError(VALIDATION_ERROR, "生效区间查询时间格式无法解析，不猜测时间语义")
        for row in reversed(self.history(variant_id)):
            start, end = parse_moment(row.get("effective_from")), parse_moment(row.get("effective_to"))
            if start is None:
                continue  # 未登记有效生效起点的历史版本不参与生效判定
            if start <= moment and (end is None or moment <= end):
                return row
        return None

    # ---------- D-06 配置三元组 ----------
    def get_config(self, key: str) -> dict:
        record = self.store.get("configs", key)
        if record is None:
            raise BackendError(VALIDATION_ERROR, f"配置项未登记：{key}")
        view = normalize_config(
            {
                "key": key,
                "value": record.get("value"),
                "source": record.get("source"),
                "status": record.get("state"),
                "effective_time": record.get("effective_time"),
                "operator": record.get("operator"),
            },
            key,
        )
        return view.as_dict()

    def configs(self) -> list[dict]:
        return [self.get_config(row["key"]) for row in self.store.list("configs")]

    def judgement(self, key: str) -> dict:
        view = self.get_config(key)
        return {
            "key": key,
            "judgement_enabled": view["judgement_enabled"],
            "value": view["value"] if view["judgement_enabled"] else None,
            "source": view["source"],
            "note": None if view["judgement_enabled"] else JUDGEMENT_DISABLED,
        }

    def configure(self, params: dict, actor=None) -> dict:
        """配置项状态流转（未回填 → 已回填（来源可追溯）→ 生效），全程留痕。"""
        obj = require_params(params, "key", "target_state")
        key, target = obj["key"], obj["target_state"]
        if target not in CONFIG_STATES:
            raise BackendError(VALIDATION_ERROR, f"未知配置状态：{target}")
        if self.store.get("configs", key) is None:
            raise BackendError(VALIDATION_ERROR, f"配置项未登记：{key}")
        # 值/来源/状态合法性先于任何落库；缺来源不得污染状态机（AC-BG-03、BR-07）
        if target in (FILLED_STATE, EFFECTIVE_STATE):
            if obj.get("value") in (None, "") or not obj.get("source"):
                raise BackendError(VALIDATION_ERROR, "回填配置项必须显式给出值与可追溯来源")

        def write_all():
            current = self.store.get("configs", key)
            if target != current["state"]:
                self.store.transition("config", "configs", key, target)
            if target in (FILLED_STATE, EFFECTIVE_STATE):
                self.store.put("configs", key, {
                    **self.store.get("configs", key),
                    "value": obj["value"],
                    "source": obj["source"],
                    "effective_time": self.clock() if target == EFFECTIVE_STATE else None,
                    "operator": actor.name if actor else None,
                    "note": "由显式回填结论写入；本实现不内置建议数值",
                })
            self.authz.audit(actor, "config-change", key, target, {"source": obj.get("source")})
            return self.get_config(key)

        return self.store.atomic(write_all)

    # ---------- master.query 语义动作 ----------
    def query(self, params: dict | None = None, actor=None) -> dict:
        obj = params or {}
        kind = obj.get("kind", "measures")
        if kind == "measures":
            return self.measure_dictionary()
        if kind == "master":
            variant = require_params(obj, "variant_id")["variant_id"]
            return {
                "variant_id": variant,
                "history": self.history(variant),
                "effective_version": self.effective_version(variant, obj.get("at_time")),
            }
        if kind == "configs":
            return {"configs": self.configs()}
        if kind == "config":
            return self.get_config(require_params(obj, "key")["key"])
        if kind == "conversion":
            return {"conversion": self.store.get("conversion_rules", "status")}
        if kind == "consistency":
            return self.assert_same_measure(obj.get("items") or [])
        raise BackendError(VALIDATION_ERROR, f"未识别的主数据查询语义：{kind}")
