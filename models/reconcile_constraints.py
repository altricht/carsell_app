"""BM-13 层级协调（独立可替换）与约束层（S-05、AC-BS-05/06、AC-BT-08）。

顺序：层级协调 → 约束层（产能封顶/非负/层级一致性/口径隔离）→ 版本化一次性写入
→ 审计 → 监控。容差数值待 S8/BO-18：未回填时给出「数值判定未启用」，
不内置容差，不补零、不假定口径相同。
"""

from __future__ import annotations

from contracts.errors import JUDGEMENT_DISABLED
from contracts.normalize import check_measure_consistency

CONSTRAINT_ORDER = ("层级协调", "约束层", "版本化一次性写入", "审计", "监控")


class Reconciler:
    """层级协调组件接口；替换实现不需改动预测任务/结果服务（DP-B6）。"""

    name = "base"

    def reconcile(self, values: dict, context: dict | None = None) -> dict:  # pragma: no cover
        raise NotImplementedError

    def check_consistency(self, children: list[float], parent: float, tolerance: object = None) -> dict:  # pragma: no cover
        raise NotImplementedError


class BottomUpReconciler(Reconciler):
    """自底向上汇总的机制实现；一致性容差由调用方从配置三元组注入。"""

    name = "bottom-up"

    def reconcile(self, values: dict, context: dict | None = None) -> dict:
        children = [float(value) for value in (values.get("children") or [])]
        parent = values.get("parent")
        check = self.check_consistency(children, parent, (context or {}).get("hierarchy_tolerance"))
        return {
            "values": values,
            "child_sum": sum(children),
            "parent_value": parent,
            "consistent": check["consistent"],
            "judgement": check["judgement"],
            "reconciler": self.name,
        }

    def check_consistency(self, children: list[float], parent: float, tolerance: object = None) -> dict:
        total = sum(children)
        exact = parent is not None and total == parent
        if tolerance is None:
            return {"consistent": exact, "judgement": JUDGEMENT_DISABLED, "note": "层级一致性容差待 S8 回填；只做结构性精确比对"}
        return {"consistent": parent is not None and abs(total - parent) <= abs(float(tolerance)), "judgement": "已启用", "note": "容差由配置三元组显式提供"}


class ConstraintLayer:
    """约束层：封顶、非负、层级一致性、口径隔离；违规显式返回而非静默放行。"""

    def __init__(self, reconciler: Reconciler | None = None) -> None:
        self.reconciler = reconciler or BottomUpReconciler()

    def replace_reconciler(self, reconciler: Reconciler) -> None:
        self.reconciler = reconciler

    def apply(self, payload: dict, context: dict | None = None) -> dict:
        ctx = context or {}
        values = dict(payload.get("values") or {})
        violations: list[str] = []
        applied: list[str] = []

        # 层级协调必须在任何约束改写数值之前完成（AC-BT-08）：
        # 预测链路已把协调结果经 ctx["reconciled"] 显式传入；组件单独调用时
        # 在本函数开头对未经改写的 values 自行协调。
        hierarchy_declared = "children" in values or "parent" in values or bool(ctx.get("hierarchy_declared"))
        if hierarchy_declared:
            reconciled = ctx.get("reconciled") or self.reconciler.reconcile(values, ctx)
            if reconciled["judgement"] == JUDGEMENT_DISABLED and not reconciled["consistent"]:
                violations.append("层级一致性：结构性精确比对不一致（容差数值判定未启用）")
            elif not reconciled["consistent"]:
                violations.append("层级一致性：超出配置容差")
        else:
            reconciled = {"consistent": True, "judgement": JUDGEMENT_DISABLED, "note": "未声明层级，不启用层级一致性数值判定", "reconciler": self.reconciler.name}

        # 非负：负值显式拒绝，不补零、不静默修正
        for key in ("point", "p10", "p50", "p90"):
            value = values.get(key)
            if isinstance(value, (int, float)) and value < 0:
                violations.append(f"非负约束：{key} 为负值")
        for value in (values.get("children") or []):
            if isinstance(value, (int, float)) and value < 0:
                violations.append("非负约束：子级为负值")

        # 产能上限封顶：上限由调用方声明，代码不内置数值
        capacity = ctx.get("capacity_limit")
        if isinstance(capacity, (int, float)):
            for key in ("point", "p10", "p50", "p90"):
                value = values.get(key)
                if isinstance(value, (int, float)) and value > capacity:
                    values[key] = capacity
                    applied.append(f"产能封顶：{key}")
            children = values.get("children")
            if isinstance(children, list):
                values["children"] = [min(value, capacity) if isinstance(value, (int, float)) else value for value in children]
                applied.append("产能封顶：children")

        # 口径隔离：跨口径/未知口径不得静默汇总
        items = ctx.get("items")
        if items is not None:
            measure = check_measure_consistency(items)
            if not measure["ok"]:
                violations.append(f"口径隔离：{measure['message']}")

        return {
            "values": values,
            "violations": violations,
            "applied": applied,
            "reconciler": self.reconciler.name,
            "reconciled": reconciled,
            "order": list(CONSTRAINT_ORDER),
            "note": "约束层在结果写入前生效；容差/产能上限均由调用方显式声明",
        }
