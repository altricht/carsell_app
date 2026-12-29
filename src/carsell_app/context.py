"""单一结果上下文对象与逐字段一致性核对（BSC-12、2.5、3.3、BAC-21/22）。

字段形状与 ``carsell/web/src/js/data.js`` 的 ``EMPTY_CONTEXT``、``web/README.md``
六个适配层注入点对齐。**未提供 / 未回填的业务值一律为 ``None``**，界面显示
「待回填」/「待判定」；服务侧不填充占位数字、不自行换算、不生成推测性结论
（BIV-01/11/12、BR-18、BAC-21、design.md 3.3）。
"""

import copy

NON_COMMITMENT = "预测 ≠ 目标：结果为带区间与假设说明的预测，不构成销量目标或经营承诺。"

PENDING_FILL = "待回填"
PENDING_JUDGEMENT = "待判定"

# design.md 2.5 第 2 条 / 3.3：导出与页面逐字段比对清单
COMPARE_FIELDS = (
    "measure_type",
    "converted",
    "source_measure",
    "dictionary_version",
    "version_ids",
    "hierarchy_levels",
    "hierarchy_path",
    "horizon",
    "unit",
    "generated_at",
    "assumptions",
    "point",
    "p10",
    "p50",
    "p90",
    "version_diff",
    "attribution",
)

# 必须随对外结果发布前校验的字段（BIV-02，IF-01 步 5）
PUBLICATION_FIELDS = ("point", "p10", "p50", "p90", "assumptions", "attribution", "hierarchy_error")

ACTION_NAMES = ("submit", "operate", "cancel", "retry", "export", "replay")

_EMPTY_CONTEXT = {
    "measure_type": None,
    "converted": None,
    "source_measure": None,
    "dictionary_version": None,
    "version_ids": None,
    "hierarchy_path": [],
    "hierarchy_levels": None,
    "horizon": None,
    "unit": None,
    "point": None,
    "p10": None,
    "p50": None,
    "p90": None,
    "assumptions": None,
    "non_commitment": NON_COMMITMENT,
    "generated_at": None,
    "version_diff": None,
    "attribution": None,
    "hierarchy_error": None,
    "pending_fill": True,
    "pending_judgement": True,
    "missing_items": [],
    "series": [],
    "rows": [],
}


def empty_context(missing_items=None):
    """每个已发布版本只有一份结果上下文对象；待回填态返回空形状。"""
    value = copy.deepcopy(_EMPTY_CONTEXT)
    value["missing_items"] = list(missing_items or [])
    return value


def _is_missing(value):
    """待回填态：None / 空串 / 空列表 / 空对象均视为缺失，不构成一致结论。"""
    return value is None or value == "" or value == [] or value == {}


def compare_contexts(page, export):
    """逐字段比对（BR-18、BAC-22）：任一侧缺失或不一致即阻断交付。"""
    mismatched = []
    for field in COMPARE_FIELDS:
        left = page.get(field) if isinstance(page, dict) else None
        right = export.get(field) if isinstance(export, dict) else None
        if _is_missing(left) or _is_missing(right) or left != right:
            mismatched.append(field)
    blocked = bool(mismatched)
    return {
        "consistent": not blocked,
        "blocked": blocked,
        "mismatched_fields": mismatched,
        "reason": (
            "导出一致性核对阻断：以下字段缺失或不一致，不生成导出物、不给出一致结论。"
            if blocked
            else ""
        ),
    }


def action_manifest():
    """``__CARSELL_ACTIONS__`` 未提供时的既定行为：动作不可用并给出原因。"""
    return {
        name: {"available": False, "reason": "动作未接入"}
        for name in ACTION_NAMES
    }


def injections(context, permission_result, task=None, version=None, export_context=None):
    """六个适配层注入点的服务侧供给形状（不新增端点、不改前端文件）。"""
    return {
        "__CARSELL_RESULT_CONTEXT__": context,
        "__CARSELL_PERMISSIONS__": permission_result,
        "__CARSELL_TASK__": task
        or {"task_id": None, "idempotency_key": None, "trajectory": []},
        "__CARSELL_VERSION__": version
        or {"sm02": None, "operator": None, "version_ids": None},
        "__CARSELL_EXPORT_CONTEXT__": export_context,
        "__CARSELL_ACTIONS__": action_manifest(),
    }
