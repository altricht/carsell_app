"""可替换存储适配器（B4 内部实现，非物理存储设计/DDL 定稿）。

`StorageAdapter` 定义最小接口；`InMemoryStorageAdapter` 是无第三方依赖的
机制起步实现。O8/BO-1 选型定稿后可整体替换，B1~B3/B5 领域语义不变（DP-B6）。
事务以进入时快照 + 异常时整体恢复表达「同一事务边界 / 一次性写入」。
"""

from __future__ import annotations

import copy
from contextlib import contextmanager


class StorageAdapter:
    """最小适配器接口；物理实现由选型决定（BO-1/O8）。"""

    def put(self, table: str, key: str, record: dict) -> dict:  # pragma: no cover - 接口
        raise NotImplementedError

    def get(self, table: str, key: str) -> dict | None:  # pragma: no cover - 接口
        raise NotImplementedError

    def delete(self, table: str, key: str) -> None:  # pragma: no cover - 接口
        """作废幂等预留等机制记录；不删除业务对象或历史日志。"""
        raise NotImplementedError

    def list(self, table: str) -> list[dict]:  # pragma: no cover - 接口
        raise NotImplementedError

    def append(self, log: str, record: dict) -> int:  # pragma: no cover - 接口
        raise NotImplementedError

    def patch_log_entry(self, log: str, index: int, patch: dict) -> dict:  # pragma: no cover - 接口
        """事务内补齐追加记录的机制留痕（不改变业务数值）。"""
        raise NotImplementedError

    def read_log(self, log: str) -> list[dict]:  # pragma: no cover - 接口
        raise NotImplementedError

    def set_pointer(self, name: str, value: object) -> None:  # pragma: no cover - 接口
        raise NotImplementedError

    def pointer(self, name: str) -> object:  # pragma: no cover - 接口
        raise NotImplementedError

    def transaction(self):  # pragma: no cover - 接口
        raise NotImplementedError


class InMemoryStorageAdapter(StorageAdapter):
    """表（键→记录）、追加日志与生效指针的机制实现；不写入任何猜测默认值。"""

    def __init__(self) -> None:
        self._tables: dict[str, dict[str, dict]] = {}
        self._logs: dict[str, list[dict]] = {}
        self._pointers: dict[str, object] = {}

    def put(self, table: str, key: str, record: dict) -> dict:
        saved = copy.deepcopy(dict(record))
        self._tables.setdefault(table, {})[str(key)] = saved
        return copy.deepcopy(saved)

    def get(self, table: str, key: str) -> dict | None:
        found = self._tables.get(table, {}).get(str(key))
        return copy.deepcopy(found) if found is not None else None

    def list(self, table: str) -> list[dict]:
        return [copy.deepcopy(row) for row in self._tables.get(table, {}).values()]

    def delete(self, table: str, key: str) -> None:
        self._tables.get(table, {}).pop(str(key), None)

    def append(self, log: str, record: dict) -> int:
        rows = self._logs.setdefault(log, [])
        rows.append(copy.deepcopy(dict(record)))
        return len(rows) - 1

    def patch_log_entry(self, log: str, index: int, patch: dict) -> dict:
        rows = self._logs.setdefault(log, [])
        if index < 0 or index >= len(rows):
            raise IndexError(f"追加日志条目不存在：{log}[{index}]")
        rows[index].update(copy.deepcopy(dict(patch)))
        return copy.deepcopy(rows[index])

    def read_log(self, log: str) -> list[dict]:
        return [copy.deepcopy(row) for row in self._logs.get(log, [])]

    def set_pointer(self, name: str, value: object) -> None:
        self._pointers[name] = copy.deepcopy(value)

    def pointer(self, name: str) -> object:
        return copy.deepcopy(self._pointers.get(name))

    @contextmanager
    def transaction(self):
        """原子边界：异常恢复整份快照，不留下半成品记录（AC-BT-04）。"""
        snapshot = (
            copy.deepcopy(self._tables),
            copy.deepcopy(self._logs),
            copy.deepcopy(self._pointers),
        )
        try:
            yield self
        except Exception:
            self._tables, self._logs, self._pointers = snapshot
            raise
