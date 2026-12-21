"""BM-04 鉴权校验点与全审计（S-09、BHB-4、5.7、AC-BG-01/02）。

角色粒度、高敏角色、鉴权/加密/脱敏实现形态待 BO-5/BO-9/BO-10/DO-10；
本模块只实现「服务端统一拦截 + 区域/品牌行级隔离 + 越权拒绝并留痕」的机制，
`AuthzPolicy` 可注入替换，不在代码里定稿角色或审批规则。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from contracts.dispatch import SENSITIVE_ACTIONS, WRITE_ACTIONS
from contracts.errors import BackendError, PERMISSION_DENIED, VALIDATION_ERROR, normalize_error
from store.domains import DomainStore

# 带对象标识、必须在服务端按对象记录复核区域/品牌范围的语义动作与能力级入口。
# 未列入的全局登记/配置类动作不涉及业务数据行，仍按显式声明范围鉴权（BO-5/DO-5 待确认粒度）。
OBJECT_SCOPE_ACTIONS = frozenset(
    {
        "task.refresh", "results.query", "results.level", "results.deviation",
        "results.version-diff", "export.request", "scenario.save", "scenario.delete",
        "alert.confirm", "alert.release", "version.freeze", "version.compare",
        "version.rollback", "version.replay",
        "actuals-backfill", "downstream-integration", "data-ingest",
    }
)


@dataclass(frozen=True)
class Actor:
    """调用方声明；权限/范围由外部策略注入，不在代码里指定角色清单。"""

    name: str
    permissions: frozenset[str] = frozenset()
    regions: frozenset[str] = frozenset()
    brands: frozenset[str] = frozenset()
    sensitive: bool = False


class AuthzPolicy:
    """可替换鉴权策略接口（BO-9/BO-10 关闭后可换实现）。"""

    def is_allowed(self, actor: Actor | None, action: str, scope: dict | None) -> tuple[bool, str]:  # pragma: no cover
        raise NotImplementedError


class DeclaredPolicy(AuthzPolicy):
    """机制级默认策略：显式权限 + 显式数据范围 + 高敏操作需显式授权标记。

    不做角色枚举、不设置权限粒度、不指定审批规则；空权限即拒绝（最小权限）。
    """

    def is_allowed(self, actor: Actor | None, action: str, scope: dict | None) -> tuple[bool, str]:
        if actor is None or not actor.name:
            return False, "缺少操作人声明"
        if action not in actor.permissions:
            return False, f"操作未被显式授权：{action}"
        if action in SENSITIVE_ACTIONS and not actor.sensitive:
            return False, f"高敏操作需显式授权标记：{action}"
        scope = scope or {}
        region = scope.get("region")
        brand = scope.get("brand")
        if region is not None and region not in actor.regions:
            return False, f"区域行级隔离拒绝：{region}"
        if brand is not None and brand not in actor.brands:
            return False, f"品牌行级隔离拒绝：{brand}"
        return True, "通过"


class AuthzAudit:
    """统一拦截 API 入参与响应、导出/订阅、配置、版本、豁免、审批、情景删除。"""

    def __init__(self, store: DomainStore, clock: Callable[[], str], policy: AuthzPolicy | None = None) -> None:
        self.store = store
        self.clock = clock
        self.policy = policy or DeclaredPolicy()

    def authorize(self, actor: Actor | None, action: str, scope: dict | None = None) -> None:
        allowed, reason = self.policy.is_allowed(actor, action, scope or {})
        if not allowed:
            self.audit(actor, "permission-denied", action, "拒绝", {"reason": reason, "scope": scope or {}})
            raise BackendError(PERMISSION_DENIED, reason)
        if action in WRITE_ACTIONS:
            self.audit(actor, "authz-check", action, "通过", {"scope": scope or {}})

    # ---------- 读侧/能力级入口的对象行级范围（BHB-4、5.7、AC-BG-01） ----------
    @staticmethod
    def _scope_of(record: object) -> dict | None:
        if not isinstance(record, dict):
            return None
        scope = {key: record[key] for key in ("region", "brand") if record.get(key) not in (None, "")}
        return scope or None

    def resolve_object_scopes(self, params: dict | None) -> list[dict]:
        """从 tasks/results/scenarios/alerts/deviations/数据源配置解析范围；解析不到返回空表。"""
        obj = dict(params or {})
        found: list[dict] = []

        def add(scope: dict | None) -> None:
            if scope is not None and scope not in found:
                found.append(scope)

        def task_scope(task_id: object) -> None:
            if task_id:
                add(self._scope_of(self.store.get("tasks", str(task_id))))

        def result_scope(version_key: object) -> None:
            if not version_key:
                return
            rows = [row for row in self.store.read("results") if row.get("version_key") == version_key]
            if rows:
                add(self._scope_of(rows[-1]))

        source_id = obj.get("source_id")
        if source_id or obj.get("records") or obj.get("lines"):
            source = self.store.get("ingest_sources", str(source_id)) if source_id else None
            rows = list(obj.get("records") or []) + list((source or {}).get("records") or [])
            lines = obj.get("lines") if obj.get("lines") is not None else (source or {}).get("lines")
            if lines:
                import json

                for line in lines:
                    try:
                        parsed = json.loads(str(line))
                    except (ValueError, TypeError):
                        continue
                    if isinstance(parsed, dict):
                        rows.append(parsed)
            for row in rows:
                add(self._scope_of(row))
        task_scope(obj.get("task_id"))
        for field in ("version", "version_key", "base_version", "left", "right", "new_version_key"):
            result_scope(obj.get(field))
        for row in self.store.read("deviations"):
            if obj.get("batch_id") and row.get("batch_id") == obj["batch_id"]:
                task_scope(row.get("task_id"))
        scenario = self.store.get("scenarios", str(obj["scenario_id"])) if obj.get("scenario_id") else None
        if scenario:
            add(self._scope_of(scenario.get("base_snapshot")))
            result_scope(scenario.get("base_version"))
        alert = self.store.get("alerts", str(obj["alert_id"])) if obj.get("alert_id") else None
        if alert:
            task_scope(alert.get("task_id"))
        subscription = self.store.get("subscriptions", str(obj["subscription_id"])) if obj.get("subscription_id") else None
        if subscription:
            task_scope((subscription.get("query_params") or {}).get("task_id"))
        return found

    def _deny(self, actor: Actor | None, action: str, reason: str, scope: dict) -> None:
        self.audit(actor, "permission-denied", action, "拒绝", {"reason": reason, "scope": dict(scope), "object_scope": dict(scope)})
        raise BackendError(PERMISSION_DENIED, reason)

    def check_object_scope(self, actor: Actor | None, action: str, params: dict | None = None,
                           declared: dict | None = None, strict: bool = True) -> list[dict] | None:
        """按对象记录复核行级范围；strict=True 时范围不可解析即 fail-closed 拒绝。"""
        if action not in OBJECT_SCOPE_ACTIONS:
            return None
        scopes = self.resolve_object_scopes(params)
        if not scopes:
            if strict:
                self._deny(actor, action, f"对象行级范围无法解析，fail-closed 拒绝：{action}", {})
            return None
        for scope in scopes:
            for key, value in (declared or {}).items():
                if key in scope and scope[key] != value:
                    self._deny(actor, action, f"声明范围与对象范围冲突，拒绝取数：{key}", scope)
            allowed, reason = self.policy.is_allowed(actor, action, scope)
            if not allowed:
                self._deny(actor, action, reason, scope)
        return scopes

    def authorize_row(self, actor: Actor | None, action: str, scope: dict | None) -> None:
        """能力级入向的单行事实校验：区域不可解析即 fail-closed，不写入跨区域/跨品牌数据。"""
        resolved = self._scope_of(scope) or {}
        if "region" not in resolved:
            self._deny(actor, action, "事实行级范围无法解析，fail-closed 拒绝", resolved)
        allowed, reason = self.policy.is_allowed(actor, action, resolved)
        if not allowed:
            self._deny(actor, action, reason, resolved)

    def audit(self, actor: Actor | None, event: str, object_ref: str, result: str, extra: dict | None = None) -> dict:
        """审计事件：操作人、时间、对象、结果（与数据变更同事务由调用方 atomic 保证）。"""
        record = {
            "event": event,
            "object": object_ref,
            "result": result,
            "operator": actor.name if actor else None,
            "time": self.clock(),
        }
        record.update(extra or {})
        self.store.append("audit", record)
        return record

    def query_audit(self, params: dict | None = None, actor: Actor | None = None) -> list[dict]:
        """审计事件可查询；`event` 参数为语义过滤，非物理分页约定。"""
        wanted = (params or {}).get("event")
        rows = self.store.read("audit")
        return [row for row in rows if wanted is None or row.get("event") == wanted]

    def audit_view(self, raw: object) -> dict:
        """供 B0 归一化错误时复用，不吞错误。"""
        return normalize_error(raw).as_dict()


@dataclass
class Scope:
    """行级范围声明容器（不引入角色/粒度定稿）。"""

    region: str | None = None
    brand: str | None = None
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"region": self.region, "brand": self.brand, **self.extra}


def require_params(params: dict | None, *names: str) -> dict:
    """通用入参必填校验（BM-03 validation-error），不填默认值。"""
    obj = dict(params or {})
    missing = [name for name in names if obj.get(name) in (None, "")]
    if missing:
        raise BackendError(VALIDATION_ERROR, f"入参缺失：{'、'.join(missing)}")
    return obj
