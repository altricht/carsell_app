"""后端装配入口：6 层分层与 18 个逻辑组件的显式指针注入（对齐 design.md 3.1/3.2）。

`Backend.dispatch()` 是 B0 唯一的语义分派入口（进程内机制分派），**不是**物理 REST
接口：物理字段名/错误码/分页/版本化路由/协议/框架/部署拓扑属 BO-4/BO-1/O8 待确认，
未配置端点时 `transport_status()` 显式返回「契约未配置」，不伪造契约响应。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from contracts.dispatch import (
    ACTION_CAPABILITIES,
    CONTRACT_CATEGORIES,
    SEMANTIC_ACTIONS,
    DispatchResult,
    check_direction,
    error_result,
    transport_status,
)
from contracts.errors import CONTRACT_UNAVAILABLE, BackendError, normalize_error
from features.registry import FeatureRegistry
from governance.authz_audit import Actor, AuthzAudit, DeclaredPolicy
from governance.observability import Observability
from ingest.adapters_schedule import AdapterRegistry, IngestScheduler
from ingest.quality_gate import QualityGate
from models.reconcile_constraints import ConstraintLayer
from models.training_backtest import TrainingBacktest
from services.deviation import DeviationService
from services.export import ExportService
from services.forecast import ForecastService
from services.master_config import MasterConfigService
from services.scenario import ScenarioService
from services.version import VersionService
from store.adapters import InMemoryStorageAdapter
from store.domains import STATE_MACHINES, DomainStore

LAYERS = {
    "B0": "契约与语义入口层（BM-01~03）",
    "B1": "应用服务层（BM-05~10）",
    "B2": "特征与模型层（BM-11~13）",
    "B3": "接入与调度层（BM-14/15）",
    "B4": "存储与对象域层（BM-16）",
    "B5": "横切治理与验证支持层（BM-04/17/18）",
}

COMPONENTS = {
    "BM-01": "contracts/dispatch.py",
    "BM-02": "contracts/normalize.py",
    "BM-03": "contracts/errors.py",
    "BM-04": "governance/authz_audit.py",
    "BM-05": "services/forecast.py",
    "BM-06": "services/scenario.py",
    "BM-07": "services/deviation.py",
    "BM-08": "services/version.py",
    "BM-09": "services/export.py",
    "BM-10": "services/master_config.py",
    "BM-11": "features/registry.py",
    "BM-12": "models/training_backtest.py",
    "BM-13": "models/reconcile_constraints.py",
    "BM-14": "ingest/adapters_schedule.py",
    "BM-15": "ingest/quality_gate.py",
    "BM-16": "store/domains.py + store/adapters.py",
    "BM-17": "governance/observability.py",
    "BM-18": "fixtures_checks/",
}


def utc_clock() -> str:
    return datetime.now(timezone.utc).isoformat()


class Backend:
    """领域组件经显式注入协作；领域间无循环依赖，存储/调度/协调可整体替换。"""

    def __init__(
        self,
        clock: Callable[[], str] | None = None,
        adapter=None,
        authz_policy: DeclaredPolicy | None = None,
        fixture_enabled: bool = False,
    ) -> None:
        self.clock = clock or utc_clock
        self.store = DomainStore(adapter or InMemoryStorageAdapter())
        self.authz = AuthzAudit(self.store, self.clock, authz_policy)
        self.monitor = Observability(self.store, self.clock)
        self.master = MasterConfigService(self.store, self.authz, self.clock)
        self.quality = QualityGate(self.store, self.authz, self.monitor, self.clock)
        self.registry = AdapterRegistry()
        self.scheduler = IngestScheduler(self.store, self.registry, self.quality, self.authz, self.monitor, self.clock)
        self.scheduler.master = self.master  # B3 显式指针注入：事实关联有效主数据版本
        self.features = FeatureRegistry(self.store, self.authz, self.monitor, self.clock)
        self.training = TrainingBacktest(self.store, self.authz, self.monitor, self.clock)
        self.constraints = ConstraintLayer()
        self.forecast = ForecastService(self.store, self.authz, self.monitor, self.master, self.training, self.constraints, self.clock, quality=self.quality)
        self.scenario = ScenarioService(self.store, self.authz, self.clock)
        self.deviation = DeviationService(self.store, self.authz, self.monitor, self.master, self.quality, self.clock)
        self.version = VersionService(self.store, self.authz, self.monitor, self.clock)
        self.export = ExportService(self.store, self.authz, self.forecast, self.clock)
        self.fixture_enabled = fixture_enabled
        self.capabilities = {
            "forecast": self.forecast,
            "results": self.forecast,
            "deviation": self.deviation,
            "version": self.version,
            "quality": self.quality,
            "authz": self.authz,
            "training": self.training,
            "master": self.master,
            "export": self.export,
            "scenario": self.scenario,
            "features": self.features,
        }

    # ---------- B0 语义分派（唯一取数/写操作入口） ----------
    def dispatch(self, category: str, action: str, params: dict | None = None, actor: Actor | None = None) -> dict:
        try:
            check_direction(category, action)
            scope = {key: (params or {}).get(key) for key in ("region", "brand") if (params or {}).get(key) is not None}
            self.authz.authorize(actor, action, scope)
            # 读侧响应前按对象记录复核行级范围（fail-closed），不能只信请求里声明的 region/brand
            self.authz.check_object_scope(actor, action, params or {}, scope)
            self.monitor.record("api-latency", f"语义分派：{action}")
            component, handler_name, _bm = ACTION_CAPABILITIES[action]
            handler = getattr(self.capabilities[component], handler_name)
            data = handler(params or {}, actor)
            return DispatchResult(True, data, action, category).as_dict()
        except BackendError as exc:
            self.monitor.record("failure-rate", f"语义分派失败：{action}/{exc.category}")
            return error_result(action, category, exc).as_dict()
        except Exception as exc:  # 未知错误兜底，不吞错误、不返回值判定结论
            self.monitor.record("failure-rate", f"语义分派未知错误：{action}")
            return error_result(action, category, {"category": "unknown", "detail": str(exc)}).as_dict()

    def request(self, action: str, params: dict | None = None, actor: Actor | None = None) -> dict:
        """前端语义动作信封 `{action, params}` 的进程内对应入口。"""
        category = SEMANTIC_ACTIONS.get(action)
        if category is None:
            return error_result(action, CONTRACT_UNAVAILABLE, {"category": CONTRACT_UNAVAILABLE, "detail": f"未登记的语义动作：{action}"}).as_dict()
        return self.dispatch(category, action, params, actor)

    # ---------- 入向 / 非前端契约类别的能力级入口（不新增语义动作） ----------
    def ingest(self, params: dict, actor: Actor | None = None) -> dict:
        self.authz.authorize(actor, "data-ingest", None)
        # 入向入口先复核数据源配置可解析的范围；单行事实在 B3 写入前 fail-closed 逐行复核
        self.authz.check_object_scope(actor, "data-ingest", params, strict=False)
        return self.scheduler.run_batch(params, actor)

    def configure_source(self, source_id: str, config: dict, actor: Actor | None = None) -> dict:
        self.authz.authorize(actor, "data-ingest", None)
        self.authz.check_object_scope(actor, "data-ingest", {"source_id": source_id, **config}, strict=False)
        return self.scheduler.configure_source(source_id, config, actor)

    def backfill(self, params: dict, actor: Actor | None = None) -> dict:
        self.authz.authorize(actor, "actuals-backfill", None)
        self.authz.check_object_scope(actor, "actuals-backfill", params)
        return self.deviation.backfill(params, actor)

    def downstream(self, params: dict, actor: Actor | None = None) -> dict:
        self.authz.authorize(actor, "downstream-integration", None)
        self.authz.check_object_scope(actor, "downstream-integration", params)
        return self.export.downstream_read(params, actor)

    # ---------- 契约与装配登记（VBU-1 结构检查用） ----------
    def transport_status(self) -> dict:
        return transport_status()

    def describe(self) -> dict:
        return {
            "layers": dict(LAYERS),
            "components": dict(COMPONENTS),
            "contract_categories": {key: dict(value) for key, value in CONTRACT_CATEGORIES.items()},
            "semantic_actions": dict(SEMANTIC_ACTIONS),
            "action_capabilities": {key: {"component": value[0], "handler": value[1], "bm": value[2]} for key, value in ACTION_CAPABILITIES.items()},
            "domains": self.store.describe_domains(),
            "state_machines": list(STATE_MACHINES),
            "monitor_kinds": self.monitor.kinds(),
        }

    def demo_fixture(self) -> dict | None:
        """演示夹具须显式开启；不伪装契约响应、不作验收证据（BM-18、AC-BG-08）。"""
        if not self.fixture_enabled:
            return None
        from fixtures_checks.demo_fixture import describe_fixture

        return describe_fixture()


def create_backend(**kwargs) -> Backend:
    return Backend(**kwargs)
