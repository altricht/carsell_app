"""六类错误类别（沿用 ``design.md`` 7.1 / 3.2 错误类别，BIV-11、BAC-26）。

错误码规范待 OD-04 / OU-13 关闭；这里只给出类别、原因与下一步，
不返回推测值、不编造错误码、不新增状态或端点。
"""

ERROR_CATEGORIES = (
    "参数/口径校验拒绝",
    "前置版本缺失",
    "质量门禁未通过",
    "任务执行失败",
    "权限拒绝",
    "待回填数值不可判定",
)


class ServiceError(Exception):
    """服务侧可预期错误，统一转换为 ``{error: {...}}`` 响应。"""

    def __init__(self, category, reason, next_step="", missing_items=None):
        if category not in ERROR_CATEGORIES:
            raise ValueError(f"错误类别必须为既有六类之一：{category!r}")
        super().__init__(reason)
        self.category = category
        self.reason = reason
        self.next_step = next_step or "核对请求参数与前置版本后重试；可在审计日志查询本次拒绝记录。"
        self.missing_items = list(missing_items or [])

    def as_dict(self):
        return {
            "error": {
                "category": self.category,
                "reason": self.reason,
                "next_step": self.next_step,
                "missing_items": self.missing_items,
            }
        }
