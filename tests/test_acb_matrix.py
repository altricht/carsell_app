"""AC-B 系列 A 类机制检查的补充执行映射（design.md 7.3；全部为机制结论，不做达标判定）。"""

import unittest

from backend import create_backend
from fixtures_checks.demo_fixture import SAMPLE_FACTS, fixture_actor, install_fixture
from services.forecast import HORIZONS

BASE = {
    "measure_type": "retail",
    "level": "车型款",
    "region": "大区-样例",
    "brand": "品牌-样例",
    "assumptions": "机制夹具假设说明（非真实业务假设）",
}


class ACBMatrixTests(unittest.TestCase):
    def setUp(self):
        self.backend = create_backend()
        self.actor = fixture_actor()
        install_fixture(self.backend)

    def start(self, **overrides):
        result = self.backend.request("forecast.start", {**BASE, "horizon": "1m", **overrides}, self.actor)
        self.assertTrue(result["ok"], result["error"])
        return result["data"]["task_id"]

    def test_AC_BD_01_02_08_dictionary_history_and_config_audit_objects(self):
        dictionary = self.backend.master.measure_dictionary()
        self.assertEqual(len(dictionary["measures"]), 6)
        self.assertFalse(dictionary["conversion"]["enabled"])
        history = self.backend.master.history("fixture-variant-1")
        self.assertTrue(history)
        self.assertIn("effective_from", history[0])
        self.assertIn("version", history[0])
        self.assertIsNone(self.backend.master.effective_version("unknown-variant"))
        config = self.backend.master.get_config("bias_tolerance")
        for key in ("value", "source", "status", "effective_time", "operator", "judgement_enabled"):
            self.assertIn(key, config)
        self.assertTrue(self.backend.authz.query_audit())

    def test_AC_BS_05_all_four_horizons_with_quantiles(self):
        for horizon in HORIZONS:
            tid = self.start(horizon=horizon)
            outcome = self.backend.forecast.run(tid, self.actor, {"attempts": [{"version_key": f"result:{horizon}"}]})
            self.assertEqual(outcome["state"], "成功")
            record = self.backend.store.read("results")[-1]
            self.assertIsNotNone(record["point"])
            self.assertEqual(set(record["interval"]), {"p10", "p50", "p90"})
            self.assertTrue(all(value is not None for value in record["interval"].values()))
            export = self.backend.request("export.request", {"task_id": tid}, self.actor)
            self.assertTrue(export["ok"])
            self.assertEqual(export["data"]["payload"]["point"], record["point"])

    def test_AC_BS_05_constraints_capacity_and_measure_and_hierarchy(self):
        tid = self.start()
        capped = self.backend.forecast.run(tid, self.actor, {"attempts": [{"capacity_limit": 1}]})
        self.assertEqual(capped["state"], "成功")
        self.assertEqual(self.backend.store.read("results")[-1]["point"], 1)
        tid2 = self.start(horizon="3m")
        negative = self.backend.constraints.apply({"values": {"point": -5}}, {})
        self.assertTrue(any("非负" in row for row in negative["violations"]))
        self.assertTrue(self.backend.constraints.apply({"values": {"point": 3}}, {"items": [{"measure_type": "retail"}, {"measure_type": "order"}]})["violations"])
        self.assertTrue(self.backend.constraints.apply({"values": {"children": [1], "parent": 9}}, {})["violations"])
        self.assertEqual(self.backend.forecast.run(tid2, self.actor, {"attempts": [{"version_key": "result:acb"}]})["state"], "成功")

    def test_AC_BT_06_four_versions_operator_time_and_replay_consistency(self):
        tid = self.start()
        self.backend.forecast.run(tid, self.actor, {"attempts": [{"version_key": "result:acb-v1"}]})
        record = self.backend.store.read("results")[-1]
        self.assertEqual(set(["data_version", "feature_version", "model_version", "params_snapshot"]),
                         set(["data_version", "feature_version", "model_version", "params_snapshot"]) & set(record["version"]))
        self.assertIn("operator", record["version"])
        self.assertIn("time", record["version"])
        self.assertIn("task_id", record)
        replayed = self.backend.version.replay({"version_key": "result:acb-v1", "new_version_key": "result:acb-v2"}, self.actor)
        self.assertTrue(replayed["new_record"])
        self.assertEqual(self.backend.store.read("results")[0]["point"], self.backend.store.read("results")[1]["point"])
        self.assertEqual(self.backend.store.read("results")[0]["interval"], self.backend.store.read("results")[1]["interval"])
        self.assertNotEqual(self.backend.store.read("results")[0]["version_key"], self.backend.store.read("results")[1]["version_key"])

    def test_AC_BA_07_inbound_duplicate_batch_dirty_data_and_unfilled_config(self):
        first = self.backend.ingest({"source_id": "fixture-source-1", "batch_id": "fixture-batch-1"}, self.actor)
        self.assertTrue(first["reused"])
        self.assertEqual(first["facts_written"], 0)
        dirty = self.backend.quality.evaluate("inbound-dirty", [dict(SAMPLE_FACTS[0], volume=-1)], self.actor, "retail")
        self.assertFalse(dirty["passed"])
        self.assertEqual(self.backend.master.judgement("deviation_alert_threshold")["note"], "数值判定未启用")
        self.backend.configure_source(
            "acb-dirty-source",
            {"kind": "records", "measure_type": "retail", "data_version": "fixture-data-v1",
             "records": [dict(SAMPLE_FACTS[0], period="2026-12", volume=-1)]},
            self.actor,
        )
        with self.assertRaises(Exception) as ctx:
            self.backend.ingest({"source_id": "acb-dirty-source", "batch_id": "inbound-dirty", "mode": "full"}, self.actor)
        self.assertIn("质量门禁", str(ctx.exception))
        self.assertEqual(ctx.exception.category, "quality-blocked")

    def test_AC_BG_05_authz_checkpoints_cover_all_sensitive_operations(self):
        from contracts.dispatch import SENSITIVE_ACTIONS

        checkpoints = {
            "master.config", "subscription.configure", "export.request", "scenario.delete",
            "version.freeze", "version.rollback", "version.replay",
            "quality.exemption", "quality.exemption.revoke", "model.approve",
        }
        self.assertEqual(checkpoints, SENSITIVE_ACTIONS)
        from governance.authz_audit import Actor

        weak = Actor(name="weak", permissions=frozenset(SENSITIVE_ACTIONS), sensitive=False)
        for action in SENSITIVE_ACTIONS:
            result = self.backend.request(action, {}, weak)
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"]["category"], "permission-denied", action)
        self.assertTrue(all(row["result"] == "拒绝" for row in self.backend.authz.query_audit({"event": "permission-denied"})))

    def test_AC_BG_06_five_monitor_kinds_have_records(self):
        self.backend.request("master.query", {"kind": "measures"}, self.actor)
        self.backend.training.build_report("acb-report")
        self.backend.features.record_drift({"feature_id": "fixture-feature-1", "detail": "机制检查"}, self.actor)
        self.backend.monitor.record("api-latency", "机制检查")
        self.backend.monitor.record("failure-rate", "机制检查")
        self.backend.monitor.record("ingest-task", "机制检查")
        kinds = set(self.backend.monitor.kinds())
        self.assertEqual(kinds, {row["kind"] for row in self.backend.monitor.records()} & kinds)
        self.assertTrue(kinds <= {row["kind"] for row in self.backend.monitor.records()})

    def test_AC_BA_09_export_same_four_elements_and_downstream_read_only(self):
        tid = self.start()
        self.backend.forecast.run(tid, self.actor, {"attempts": [{"version_key": "result:acb-export"}]})
        query = self.backend.request("results.query", {"task_id": tid}, self.actor)
        export = self.backend.request("export.request", {"task_id": tid, "version": "result:acb-export"}, self.actor)
        self.assertEqual(query["data"]["result"]["fourElements"], export["data"]["payload"]["four_elements"])
        self.assertEqual(self.backend.export.export_records()[0]["status"], "完整结果")
        with self.assertRaises(Exception):
            self.backend.export.downstream_writeback({}, self.actor)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
