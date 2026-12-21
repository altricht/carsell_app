"""VBU-2/3 配置化接入、质量门禁与豁免闭环（AC-BS-02、AC-BD-02/04/05、AC-BT-02）。"""

import json
import unittest

from backend import create_backend
from contracts.errors import BackendError
from fixtures_checks.demo_fixture import SAMPLE_FACTS, fixture_actor, install_fixture
from governance.authz_audit import Actor
from ingest.adapters_schedule import SourceAdapter


def fact(**overrides):
    row = dict(SAMPLE_FACTS[0])
    row.update(overrides)
    return row


class IngestQualityTests(unittest.TestCase):
    def setUp(self):
        self.backend = create_backend()
        self.actor = fixture_actor()
        self.fixture = install_fixture(self.backend)

    def configure(self, source_id, lines, **extra):
        config = {"kind": "json-lines", "measure_type": "retail", "data_version": "fixture-data-v1", "lines": lines}
        config.update(extra)
        return self.backend.configure_source(source_id, config, self.actor)

    def test_config_driven_new_source_and_batch_idempotency(self):
        lines = [json.dumps(fact(period="2026-03", volume=15)), json.dumps(fact(period="2026-04", volume=16))]
        self.configure("extra-source", lines)
        before = len(self.backend.store.facts())
        first = self.backend.ingest({"source_id": "extra-source", "batch_id": "extra-batch", "mode": "full"}, self.actor)
        self.assertEqual(first["facts_written"], 2)
        second = self.backend.ingest({"source_id": "extra-source", "batch_id": "extra-batch", "mode": "full"}, self.actor)
        self.assertTrue(second["reused"])
        self.assertEqual(second["facts_written"], 0)
        self.assertEqual(len(self.backend.store.facts()), before + 2)
        report = self.backend.request("results.quality-report", {"batch_id": "extra-batch"}, self.actor)
        self.assertTrue(report["ok"])
        self.assertEqual(len(report["data"][0]["rules"]), 5)

    def test_incremental_cursor_and_retry_plan(self):
        lines = [json.dumps(fact(period="2026-05", volume=17)), json.dumps(fact(period="2026-06", volume=18))]
        self.configure("cursor-source", lines)
        first = self.backend.ingest({"source_id": "cursor-source", "batch_id": "cursor-b1", "mode": "incremental"}, self.actor)
        self.assertEqual(first["facts_written"], 2)
        new_lines = lines + [json.dumps(fact(period="2026-07", volume=19))]
        self.configure("cursor-source", new_lines)
        second = self.backend.ingest({"source_id": "cursor-source", "batch_id": "cursor-b2", "mode": "incremental"}, self.actor)
        self.assertEqual(second["facts_written"], 1)  # 断点续传只取新增部分

        class Flaky(SourceAdapter):
            kind = "flaky"

            def __init__(self):
                self.calls = 0

            def fetch(self, config, cursor):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("机制夹具模拟采集失败")
                return [{**fact(period="2026-08", volume=20), "_cursor": 0}]

        adapter = Flaky()
        self.backend.registry.register("flaky", adapter)
        self.configure("retry-source", [], kind="flaky")
        result = self.backend.ingest(
            {"source_id": "retry-source", "batch_id": "retry-b1", "mode": "full", "attempt_plan": ["first", "second"]},
            self.actor,
        )
        self.assertEqual(result["state"], "通过")
        self.assertEqual(adapter.calls, 2)
        self.assertTrue(any(row.get("alert") for row in self.backend.monitor.records("ingest-task")))

    def test_five_quality_rules_each_report_and_alert(self):
        q = self.backend.quality
        cases = {
            "完整性": [fact(etl_time=None)],
            "唯一性": [fact(), fact()],
            "一致性": [fact(), fact(measure_type="wholesale")],
            "及时性": [fact(etl_time="")],
            "异常检测": [fact(volume=-1)],
        }
        for rule, facts in cases.items():
            report = q.evaluate(f"check-{rule}", facts, self.actor, "retail")
            row = next(row for row in report["results"] if row["rule"] == rule)
            self.assertEqual(row["status"], "不通过", rule)
            self.assertTrue(row["issues"])
            self.assertFalse(report["passed"])
        # 及时性数值 SLA 未回填时只给「数值判定未启用」
        timeliness = q.check_timeliness([fact()])
        self.assertEqual(timeliness["status"], "数值判定未启用")
        self.assertEqual(set(r["rule"] for r in q.evaluate("check-all", [fact()], self.actor)["results"]),
                         {"完整性", "唯一性", "一致性", "及时性", "异常检测"})

    def test_quality_gate_blocks_dirty_data(self):
        self.configure("dirty-source", [json.dumps(fact(period="2026-09", volume=-3))])
        with self.assertRaises(BackendError) as ctx:
            self.backend.ingest({"source_id": "dirty-source", "batch_id": "dirty-b1", "mode": "full"}, self.actor)
        self.assertEqual(ctx.exception.category, "quality-blocked")
        self.assertEqual(self.backend.store.get("batches", "dirty-b1")["state"], "不通过")
        self.assertEqual(len([row for row in self.backend.store.facts() if row["period"] == "2026-09"]), 0)

    def test_exemption_auth_expiry_revoke_and_audit(self):
        q = self.backend.quality
        weak = Actor(name="weak", permissions=frozenset({"quality.exemption"}), sensitive=False)
        with self.assertRaises(BackendError):
            q.register_exemption({"exemption_id": "e0", "batch_id": "b0", "fields": ["volume"], "expires_at": "2099-01-01T00:00:00+00:00"}, weak)
        self.configure("exempt-source", [json.dumps(fact(period="2026-10", volume=-5))])
        q.register_exemption({"exemption_id": "e1", "batch_id": "exempt-b1", "fields": ["volume"], "expires_at": "2000-01-01T00:00:00+00:00"}, self.actor)
        self.assertIsNone(q.active_exemption("e1", "exempt-b1"))  # 过期失效
        q.register_exemption({"exemption_id": "e2", "batch_id": "exempt-b1", "fields": ["volume"], "expires_at": "2099-01-01T00:00:00+00:00"}, self.actor)
        self.assertIsNotNone(q.active_exemption("e2", "exempt-b1"))
        q.revoke_exemption({"exemption_id": "e2"}, self.actor)
        self.assertIsNone(q.active_exemption("e2", "exempt-b1"))  # 撤销后门禁恢复
        q.register_exemption({"exemption_id": "e3", "batch_id": "exempt-b1", "fields": ["volume"], "expires_at": "2099-01-01T00:00:00+00:00"}, self.actor)
        result = self.backend.ingest(
            {"source_id": "exempt-source", "batch_id": "exempt-b1", "mode": "full", "exemption_id": "e3"}, self.actor
        )
        self.assertEqual(result["state"], "已登记豁免")
        self.assertTrue(any(row["event"] == "exemption-register" for row in self.backend.authz.query_audit()))

    def test_fact_write_requires_effective_master_version(self):
        self.configure("no-master-source", [json.dumps(fact(period="2026-11", variant_id="unknown-variant"))])
        with self.assertRaises(BackendError) as ctx:
            self.backend.ingest({"source_id": "no-master-source", "batch_id": "no-master-b1", "mode": "full"}, self.actor)
        self.assertEqual(ctx.exception.category, "validation-error")
        self.assertIn("无有效主数据版本", str(ctx.exception))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
