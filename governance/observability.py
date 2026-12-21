"""BM-17 五类监控记录与告警（5.7、AC-BG-06、AC-BT-05）。

量化 SLA、通道与告警阈值待 BO-11/O3；本模块只记录机制性观测与告警，
不内置任何数值界，不判定可用性或性能达标。
"""

from __future__ import annotations

from typing import Callable

from store.domains import DomainStore

MONITOR_KINDS = {
    "ingest-task": "采集任务",
    "feature-drift": "特征漂移",
    "model-accuracy": "模型精度",
    "api-latency": "接口耗时",
    "failure-rate": "失败率",
}


class Observability:
    def __init__(self, store: DomainStore, clock: Callable[[], str]) -> None:
        self.store = store
        self.clock = clock

    def record(self, kind: str, detail: str, observed: object = None) -> dict:
        if kind not in MONITOR_KINDS:
            raise ValueError(f"未知监控类别：{kind}")
        row = {
            "kind": kind,
            "label": MONITOR_KINDS[kind],
            "detail": detail,
            "observed": observed,
            "time": self.clock(),
            "note": "仅为机制性观测记录；量化界/通道/阈值待 BO-11/O3 确认",
        }
        self.store.append("monitoring", row)
        return row

    def alert(self, kind: str, detail: str) -> dict:
        if kind not in MONITOR_KINDS:
            raise ValueError(f"未知监控类别：{kind}")
        row = {
            "kind": kind,
            "label": MONITOR_KINDS[kind],
            "detail": detail,
            "alert": True,
            "time": self.clock(),
            "note": "告警机制记录；告警阈值与通道待 BO-11",
        }
        self.store.append("monitoring", row)
        return row

    def records(self, kind: str | None = None) -> list[dict]:
        rows = self.store.read("monitoring")
        return [row for row in rows if kind is None or row.get("kind") == kind]

    def kinds(self) -> dict:
        return dict(MONITOR_KINDS)
