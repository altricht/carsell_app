"""carsell_app · 车辆销售预测软件后端最小实现载体。

实现层的最小载体：仅依赖 Python 标准库，进程内存储，单入口 HTTP 服务，
复用 ``carsell`` 仓库既有 ``measures`` / ``metrics`` / ``baseline`` 基础件。

本选择不构成对 BIV-09 / AD-1 / OD-01「技术中立」的关闭：语言、框架、
Web 服务器、数据库、调度器与部署编排仍待 S3 数据规模结论与 S8 评审确定。
"""

__all__ = ["base", "context", "errors", "interfaces", "permissions", "server", "service", "store"]
