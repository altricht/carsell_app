"""统一权限判定来源与审计（BSC-13、BIV-12、BR-15、BAC-23、IF-07）。

页面、导出、订阅、API 与写操作二次校验共用 ``decide()`` 一个来源；
前端显隐不是判定来源。权限矩阵（8.1 与 4.1 P 表冲突、F-02 / OU-04 / OD-02）
未关闭，故配置只表达区域 / 品牌隔离维度与 capability 标识，**不裁定角色×能力矩阵**，
不内置任何账号、口令、令牌或密钥。
"""

from datetime import datetime, timezone


def decide(config, actor, capability, region=None, brand=None):
    """返回统一判定结果 ``{capabilities, denyReason, allowed, capability}``。"""
    actors = (config or {}).get("actors", {})
    entry = actors.get(actor) if actor else None
    if entry is None:
        return {
            "capabilities": [],
            "denyReason": "权限判定结果待回填：操作入口暂不可用，请联系管理员补齐统一权限判定来源。",
            "allowed": False,
            "capability": capability,
        }
    capabilities = list(entry.get("capabilities", []))
    scope = entry.get("scope", {})
    regions = scope.get("regions")
    brands = scope.get("brands")
    in_scope = (not regions or region in regions) and (not brands or brand in brands)
    allowed = capability in capabilities and in_scope
    if not allowed:
        reason = (
            "越权拒绝：区域 / 品牌隔离范围不匹配，可在审计日志查询。"
            if capability in capabilities
            else f"越权拒绝：统一权限判定结果不含「{capability}」操作，可在审计日志查询。"
        )
    else:
        reason = ""
    return {
        "capabilities": capabilities,
        "denyReason": reason,
        "allowed": allowed,
        "capability": capability,
    }


def audit(entries, actor, operation, target, result, change=""):
    """全链写操作与越权拒绝留痕（操作人 / 时间 / 对象 / 变更 / 结果）。"""
    entries.append(
        {
            "actor": actor,
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "operation": operation,
            "target": target,
            "change": change,
            "result": result,
        }
    )
