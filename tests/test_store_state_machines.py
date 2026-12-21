"""VBU-2 对象域、7 类状态机、幂等、事务与版本追加（AC-BD-03/07/08、AC-BT-01~08）。"""

import unittest

from contracts.errors import BackendError
from store.adapters import InMemoryStorageAdapter
from store.domains import STATE_MACHINES, DomainStore


def fact(**overrides):
    row = {
        "period": "2026-01",
        "variant_id": "v1",
        "region": "大区-样例",
        "channel_type": "经销",
        "measure_type": "retail",
        "data_version": "d1",
        "etl_time": "2026-02-01T00:00:00+00:00",
        "volume": 10,
    }
    row.update(overrides)
    return row


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = DomainStore(InMemoryStorageAdapter())

    def test_seven_state_machines_legal_and_illegal(self):
        self.assertEqual(len(STATE_MACHINES), 7)
        self.store.set_state("task", "tasks", "t1", "待执行")
        self.assertEqual(self.store.transition("task", "tasks", "t1", "运行中")["state"], "运行中")
        with self.assertRaises(BackendError) as ctx:
            self.store.transition("task", "tasks", "t1", "待执行X")
        self.assertEqual(ctx.exception.category, "validation-error")
        self.assertEqual(self.store.get("tasks", "t1")["state"], "运行中")
        # 其余 6 类状态机各走一次合法流转
        cases = [
            ("version", "versions", "v", "已生成", "已冻结"),
            ("scenario", "scenarios", "s", "草稿", "已命名保存"),
            ("alert", "alerts", "a", "未触发", "已触发"),
            ("batch", "batches", "b", "接入中", "质量校验"),
            ("model", "models", "m", "已注册", "审批通过"),
            ("config", "configs", "c", "未回填", "已回填（来源可追溯）"),
        ]
        for machine, table, key, start, target in cases:
            self.store.set_state(machine, table, key, start)
            self.assertEqual(self.store.transition(machine, table, key, target)["state"], target)

    def test_fact_requires_measure_version_etl_and_unique_grain(self):
        row = self.store.put_fact(fact())
        self.assertEqual(row["measure_type"], "retail")
        self.assertIn("grain_key", row)
        self.assertEqual(len(self.store.facts("d1")), 1)
        with self.assertRaises(BackendError):
            self.store.put_fact(fact(measure_type=None))
        with self.assertRaises(BackendError):
            self.store.put_fact(fact(data_version=None))
        with self.assertRaises(BackendError):
            self.store.put_fact(fact(etl_time=None))
        with self.assertRaises(BackendError):
            self.store.put_fact(fact())
        self.assertEqual(len(self.store.facts()), 1)

    def test_version_append_freeze_pointer_and_rollback(self):
        self.store.append_versioned("results", {"version_key": "r1", "point": 10}, "r1")
        self.store.set_active_pointer("results", "r1")
        self.store.freeze_version("results", "r1")
        with self.assertRaises(BackendError):
            self.store.append_versioned("results", {"version_key": "r1", "point": 20}, "r1")
        self.store.append_versioned("results", {"version_key": "r2", "point": 11}, "r2")
        self.store.set_active_pointer("results", "r1")  # 回滚只切指针
        self.assertEqual(self.store.active_pointer("results"), "r1")
        self.assertEqual(len(self.store.read("results")), 2)

    def test_idempotency_reserve_reuses_record(self):
        first, created = self.store.reserve("task", {"a": 1, "b": 2})
        self.assertTrue(created)
        second, created_again = self.store.reserve("task", {"b": 2, "a": 1})
        self.assertFalse(created_again)
        self.assertEqual(first["key"], second["key"])

    def test_atomic_rollback_leaves_no_partial_records(self):
        def write_then_fail():
            self.store.put_fact(fact())
            self.store.append("results", {"version_key": "r1"})
            raise RuntimeError("模拟写入过程中失败")

        with self.assertRaises(RuntimeError):
            self.store.atomic(write_then_fail)
        self.assertEqual(self.store.facts(), [])
        self.assertEqual(self.store.read("results"), [])
        self.assertEqual(self.store.list("fact_grain"), [])

    def test_require_success_blocks_partial_results(self):
        self.store.set_state("task", "tasks", "t1", "运行中")
        with self.assertRaises(BackendError) as ctx:
            self.store.require_success("t1")
        self.assertEqual(ctx.exception.category, "task-failed")
        self.store.transition("task", "tasks", "t1", "成功")
        self.assertEqual(self.store.require_success("t1")["state"], "成功")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
