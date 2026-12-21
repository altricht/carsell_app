"""BM-03 错误类别与状态语义。

对齐 `carsell/web/contract/errors.js` 已登记的 7 类**错误类别语义**（观察值）；
这里的字符串是语义标签，不是物理错误码。物理错误码取值、分页与路由待 BO-4/O16/DO-2。
不吞错误、不填默认阈值、不返回「达标/不达标」结论。
"""

from __future__ import annotations

from dataclasses import dataclass, field

# 语义标签（非物理错误码）
MEASURE_CONFLICT = "measure-conflict"
PERMISSION_DENIED = "permission-denied"
QUALITY_BLOCKED = "quality-blocked"
TASK_FAILED = "task-failed"
VALIDATION_ERROR = "validation-error"
CONTRACT_UNAVAILABLE = "contract-unavailable"
UNKNOWN = "unknown"

ERROR_CATEGORIES = frozenset(
    {
        MEASURE_CONFLICT,
        PERMISSION_DENIED,
        QUALITY_BLOCKED,
        TASK_FAILED,
        VALIDATION_ERROR,
        CONTRACT_UNAVAILABLE,
        UNKNOWN,
    }
)

# 前端 errors.js 的别名（观察值），仅用于语义归一化，不构成物理映射定稿。
ERROR_ALIASES = {
    "measure_conflict": MEASURE_CONFLICT,
    "permission_denied": PERMISSION_DENIED,
    "quality_blocked": QUALITY_BLOCKED,
    "task_failed": TASK_FAILED,
    "validation_error": VALIDATION_ERROR,
    "contract_unavailable": CONTRACT_UNAVAILABLE,
}

# 可读原因（与前端提示语义一致，不含任何数值阈值）
MESSAGES = {
    MEASURE_CONFLICT: "跨口径混加被拒绝，请先按口径字典换算并标注",
    PERMISSION_DENIED: "权限不足：该数据范围或操作不可访问（后端鉴权为准）",
    QUALITY_BLOCKED: "数据质量门禁受阻：脏数据不展示为有效预测；有效豁免另行标注",
    TASK_FAILED: "预测任务失败：不展示部分结果，可重试",
    VALIDATION_ERROR: "入参校验未通过：请修正标识的必填项后重试",
    CONTRACT_UNAVAILABLE: "契约未配置或未联调：仅可走查机制与占位态，不产生业务数值",
    UNKNOWN: "发生未分类错误：不展示半成品数值，可重试或联系管理员",
}

# 语义提示（BHB-2/9、AC-BG-03/04）：未回填不得写成达标结论
PLACEHOLDER = "待调研确认"
JUDGEMENT_DISABLED = "数值判定未启用"
MEASURE_UNCONFIGURED = "口径未配置"
VERSION_UNCONFIGURED = "版本未配置"
CONTRACT_NOTICE = (
    "契约未配置：物理字段名、错误码、分页、版本化路由与联调环境待 "
    "O16/DO-2/FO-4/BO-4 关闭；当前仅可走查机制与占位态"
)

# 可重试标志只按语义类别区分，不含重试次数或超时数值（BO-11 待确认）
_RETRYABLE = frozenset({TASK_FAILED, VALIDATION_ERROR, UNKNOWN})


class BackendError(Exception):
    """服务端可区分的语义错误；由 B0 统一归一化为 {category, detail, retryable}。"""

    def __init__(self, category: str, detail: str | None = None, retryable: bool | None = None):
        self.category = category if category in ERROR_CATEGORIES else UNKNOWN
        self.detail = detail or MESSAGES[self.category]
        self.retryable = self.category in _RETRYABLE if retryable is None else bool(retryable)
        super().__init__(f"[{self.category}] {self.detail}")


@dataclass(frozen=True)
class ErrorView:
    """B0 输出的错误语义对象（不含物理错误码）。"""

    category: str
    detail: str | None
    retryable: bool
    message: str

    def as_dict(self) -> dict:
        return {
            "category": self.category,
            "detail": self.detail,
            "retryable": self.retryable,
            "message": self.message,
        }


def normalize_error(raw: object) -> ErrorView:
    """归一化任意来源的错误；未知类别落到可读通用错误，不吞错误。"""
    if isinstance(raw, BackendError):
        return ErrorView(raw.category, raw.detail, raw.retryable, MESSAGES[raw.category])
    obj = raw if isinstance(raw, dict) else {"detail": str(raw)}
    candidate = (
        obj.get("category")
        or obj.get("error_category")
        or obj.get("code")
        or obj.get("type")
    )
    category = candidate if candidate in ERROR_CATEGORIES else ERROR_ALIASES.get(candidate, UNKNOWN)
    detail = obj.get("detail") or obj.get("message")
    return ErrorView(category, detail, category in _RETRYABLE, MESSAGES[category])


def validation_error(detail: str) -> BackendError:
    return BackendError(VALIDATION_ERROR, detail)


def measure_conflict(detail: str | None = None) -> BackendError:
    return BackendError(MEASURE_CONFLICT, detail or MESSAGES[MEASURE_CONFLICT])


def quality_blocked(detail: str) -> BackendError:
    return BackendError(QUALITY_BLOCKED, detail)


@dataclass(frozen=True)
class TaskView:
    """BM-03/BM-05 的任务状态语义；未知状态不假定成功。"""

    id: str | None
    state: str
    retryable: bool
    succeeded: bool
    reason: str | None = None
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "task_id": self.id,
            "state": self.state,
            "retryable": self.retryable,
            "succeeded": self.succeeded,
            "reason": self.reason,
        }
