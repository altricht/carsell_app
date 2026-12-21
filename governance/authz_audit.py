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
