"""七类既有接口清单与单入口分派（BAPI-01~07 / BII-01~07、design.md 3.2、BAC-01）。

清单与 ``product-design/design.md`` 7.1 逐项一致：**不新增端点、不改方向、
不新增写向下游业务系统的端点**（BIV-08、BR-16）。所有七类接口由同一个既有
服务入口 ``POST /`` 按 ``interface`` 字段分派，因此相对既有清单没有新增 HTTP 端点；
字段名 / 错误码规范待 S8 冻结与详细设计（OD-04 / OU-13）确认。
"""

from .errors import ServiceError

INTERFACES = (
    {"id": "BAPI-01", "direction": "入", "category": "数据源接入 API / 文件通道",
     "handler": "ingest", "write_to_downstream": False},
    {"id": "BAPI-02", "direction": "出 / 内", "category": "预测发起 API",
     "handler": "submit_prediction", "write_to_downstream": False},
    {"id": "BAPI-03", "direction": "出", "category": "预测结果查询 API",
     "handler": "get_result", "write_to_downstream": False},
    {"id": "BAPI-04", "direction": "入", "category": "实际值回填 API",
     "handler": "backfill", "write_to_downstream": False},
    {"id": "BAPI-05", "direction": "出", "category": "主数据与口径字典 API",
     "handler": "dictionary", "write_to_downstream": False},
    {"id": "BAPI-06", "direction": "出", "category": "报表导出 / 订阅",
     "handler": "export", "write_to_downstream": False},
    {"id": "BAPI-07", "direction": "出", "category": "下游系统集成（只读）",
     "handler": "integration", "write_to_downstream": False},
)

_BY_ID = {item["id"]: item for item in INTERFACES}


def dispatch(service, interface, payload=None, actor=None):
    """按接口类别分派；未知类别按「参数/口径校验拒绝」给出原因与下一步。"""
    spec = _BY_ID.get(interface)
    if spec is None:
        raise ServiceError(
            "参数/口径校验拒绝",
            f"未知接口类别 {interface!r}；仅支持既有七类接口（7.1 / BAPI-01~07）",
            "核对接口清单，不新增端点、不改方向。",
        )
    handler = getattr(service, spec["handler"])
    return {
        "interface": spec["id"],
        "direction": spec["direction"],
        "result": handler(actor, payload or {}),
    }
