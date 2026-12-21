"""BM-01 契约类别登记、方向校验与语义动作→能力分派。

DRD 9 的 7 类契约类别是**能力级**类别；`SEMANTIC_ACTIONS` 的 28 个动作转录自
`carsell/web/contract/client.js` 已登记的观察值（FD-O1/BO-4 未关闭），不是新接口。
右侧 `ACTION_CAPABILITIES` 是服务端能力落点（BM 编号 + 组件/能力名），由
`runtime.Backend` 显式注入，不在此处 import B1~B5（无循环依赖）。
物理端点、信封、分页与版本化路由未配置时返回「契约未配置」（BM-01）。
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import CONTRACT_NOTICE, CONTRACT_UNAVAILABLE, BackendError, normalize_error

# 7 类契约类别（DRD 9）；direction 为服务端方向，frontend_entry 为前端是否消费。
CONTRACT_CATEGORIES = {
    "data-ingest": {
        "id": "data-ingest",
        "label": "数据源接入 API / 文件通道",
        "direction": "入",
        "frontend_entry": False,
        "capability": "ingest",
        "bm": ("BM-14", "BM-15", "BM-16", "BM-17"),
        "semantics": "销量、价格、库存、产能、外部指标；批次标识 + 口径 + 数据版本",
        "constraints": "幂等、五类质量报告、脏数据拒绝、有效豁免闭环",
    },
    "forecast-start": {
        "id": "forecast-start",
        "label": "预测发起 API",
        "direction": "出/内",
        "frontend_entry": True,
        "capability": "forecast",
        "bm": ("BM-01", "BM-02", "BM-04", "BM-05"),
        "semantics": "口径、层级、周期、情景参数 → 预测任务 ID",
        "constraints": "口径/权限/参数校验；幂等；返回明确错误与状态",
    },
    "result-query": {
        "id": "result-query",
        "label": "预测结果查询 API",
        "direction": "出",
        "frontend_entry": True,
        "capability": "results",
        "bm": ("BM-01", "BM-02", "BM-05", "BM-08", "BM-09"),
        "semantics": "点预测、区间、归因、版本信息（及层级/差异/质量/审计/回测等语义结果）",
        "constraints": "按版本查询；口径标识与四要素随响应；不返回部分结果",
    },
    "actuals-backfill": {
        "id": "actuals-backfill",
        "label": "实际值回填 API",
        "direction": "入",
        "frontend_entry": False,
        "capability": "backfill",
        "bm": ("BM-15", "BM-07", "BM-17"),
        "semantics": "触发偏差计算与预警",
        "constraints": "质量门禁；阈值未回填时不启用数值判定",
    },
    "master-data": {
        "id": "master-data",
        "label": "主数据与口径字典 API",
        "direction": "出",
        "frontend_entry": True,
        "capability": "master",
        "bm": ("BM-10", "BM-02"),
        "semantics": "供前端与下游对齐编码与口径；配置项三元组",
        "constraints": "版本与生效区间可查；换算规则未双签不可启用",
    },
    "report-export-subscription": {
        "id": "report-export-subscription",
        "label": "报表导出 / 订阅",
        "direction": "出",
        "frontend_entry": True,
        "capability": "export",
        "bm": ("BM-09", "BM-02", "BM-04"),
        "semantics": "文件与定时推送",
        "constraints": "与页面一致；带口径/版本/假设说明；记录可查",
    },
    "downstream-integration": {
        "id": "downstream-integration",
        "label": "下游系统集成（只读消费）",
        "direction": "出",
        "frontend_entry": False,
        "capability": "downstream",
        "bm": ("BM-09", "BM-01", "BM-04"),
        "semantics": "产销协同、供应链、BI 消费",
        "constraints": "只读消费，V1.0 不回写业务系统（HB-9）",
    },
}

# 28 个语义动作（观察值转录，未增未减）：动作 → 契约类别 id
SEMANTIC_ACTIONS = {
    "forecast.start": "forecast-start",
    "task.refresh": "forecast-start",
    "results.query": "result-query",
    "results.level": "result-query",
    "results.deviation": "result-query",
    "results.versions": "result-query",
    "results.version-diff": "result-query",
    "results.quality-report": "result-query",
    "results.audit": "result-query",
    "results.backtest-report": "result-query",
    "master.query": "master-data",
    "master.config": "master-data",
    "export.request": "report-export-subscription",
    "subscription.query": "report-export-subscription",
    "subscription.configure": "report-export-subscription",
    "scenario.save": "result-query",
    "scenario.delete": "result-query",
    "alert.confirm": "result-query",
    "alert.release": "result-query",
    "version.freeze": "result-query",
    "version.compare": "result-query",
    "version.rollback": "result-query",
    "version.replay": "result-query",
    "quality.exemption": "master-data",
    "quality.exemption.revoke": "master-data",
    "feature.register": "master-data",
    "model.submit": "master-data",
    "model.approve": "master-data",
}

# 语义动作 → 服务端能力落点（BM-01 分派表）；capability.handler 由 Backend 注入。
ACTION_CAPABILITIES = {
    "forecast.start": ("forecast", "start", "BM-05"),
    "task.refresh": ("forecast", "status", "BM-05"),
    "results.query": ("forecast", "results_query", "BM-05/BM-02"),
    "results.level": ("forecast", "level_query", "BM-05/BM-02"),
    "results.deviation": ("deviation", "query", "BM-07"),
    "results.versions": ("version", "info", "BM-08"),
    "results.version-diff": ("version", "compare", "BM-08"),
    "results.quality-report": ("quality", "report", "BM-15"),
    "results.audit": ("authz", "query_audit", "BM-04"),
    "results.backtest-report": ("training", "report", "BM-12"),
    "master.query": ("master", "query", "BM-10"),
    "master.config": ("master", "configure", "BM-10"),
    "export.request": ("export", "request", "BM-09"),
    "subscription.query": ("export", "subscription_query", "BM-09"),
    "subscription.configure": ("export", "subscription_configure", "BM-09"),
    "scenario.save": ("scenario", "save", "BM-06"),
    "scenario.delete": ("scenario", "delete", "BM-06"),
    "alert.confirm": ("deviation", "confirm_alert", "BM-07"),
    "alert.release": ("deviation", "release_alert", "BM-07"),
    "version.freeze": ("version", "freeze", "BM-08"),
    "version.compare": ("version", "compare", "BM-08"),
    "version.rollback": ("version", "rollback", "BM-08"),
    "version.replay": ("version", "replay", "BM-08"),
    "quality.exemption": ("quality", "register_exemption", "BM-15"),
    "quality.exemption.revoke": ("quality", "revoke_exemption", "BM-15"),
    "feature.register": ("features", "register", "BM-11"),
    "model.submit": ("training", "submit", "BM-12"),
    "model.approve": ("training", "approve", "BM-12"),
}

# 高敏操作校验点（机制级登记，不指定最终角色/审批规则，BO-10/DO-10 待确认）
SENSITIVE_ACTIONS = frozenset(
    {
        "master.config",
        "subscription.configure",
        "export.request",
        "scenario.delete",
        "version.freeze",
        "version.rollback",
        "version.replay",
        "quality.exemption",
        "quality.exemption.revoke",
        "model.approve",
    }
)

# 需要服务端写操作审计的语义动作（BM-04）
WRITE_ACTIONS = frozenset(SENSITIVE_ACTIONS | {"forecast.start", "scenario.save", "alert.confirm", "alert.release", "feature.register", "model.submit", "version.compare"})


def category_of(action: str) -> str | None:
    return SEMANTIC_ACTIONS.get(action)


def check_direction(category: str, action: str | None = None) -> None:
    """方向校验：前端消费的语义动作不得落入入向/非前端类别。"""
    meta = CONTRACT_CATEGORIES.get(category)
    if meta is None:
        raise BackendError(CONTRACT_UNAVAILABLE, f"未登记的契约类别：{category}")
    if action is not None:
        expected = category_of(action)
        if expected is None:
            raise BackendError(CONTRACT_UNAVAILABLE, f"未登记的语义动作：{action}")
        if expected != category:
            raise BackendError(CONTRACT_UNAVAILABLE, f"语义动作 {action} 不属于契约类别 {category}")
        if not meta["frontend_entry"]:
            raise BackendError(CONTRACT_UNAVAILABLE, "该契约类别不是前端取数入口")


@dataclass(frozen=True)
class DispatchResult:
    """B0 统一返回：明确标注为机制分派，不伪装成物理契约响应。"""

    ok: bool
    data: object
    action: str
    category: str
    mode: str = "mechanism-dispatch"
    error: dict | None = None
    notice: str | None = CONTRACT_NOTICE

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "data": self.data,
            "mode": self.mode,
            "action": self.action,
            "category": self.category,
            "error": self.error,
            "notice": self.notice,
        }


def error_result(action: str, category: str, raw: object) -> DispatchResult:
    view = normalize_error(raw)
    return DispatchResult(False, None, action, category, error=view.as_dict())


def transport_status(configured_endpoints: dict | None = None) -> dict:
    """物理契约登记状态；未配置任何端点时显式返回「契约未配置」。"""
    endpoints = dict(configured_endpoints or {})
    return {
        "mode": "contract" if endpoints else "contract-unavailable",
        "category": CONTRACT_UNAVAILABLE,
        "detail": "契约未配置" if not endpoints else None,
        "notice": CONTRACT_NOTICE if not endpoints else None,
        "endpoints": endpoints,
    }
