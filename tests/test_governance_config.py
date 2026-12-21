"""VBU-5/7 治理横切：鉴权、审计、配置追溯、监控与样例隔离（AC-BG-01~08）。"""

import unittest

from backend import create_backend
from contracts.dispatch import SEMANTIC_ACTIONS
from contracts.errors import JUDGEMENT_DISABLED, BackendError
from fixtures_checks.demo_fixture import CAPABILITY_TOKENS, FIXTURE_SOURCE, FIXTURE_VERSION, SAMPLE_FACTS, fixture_actor, install_fixture
from governance.authz_audit import Actor
from services.master_config import UNFILLED_CONFIG_KEYS


class GovernanceTests(unittest.TestCase):
    def setUp(self):
        self.backend = create_backend()
        self.actor = fixture_actor()
        install_fixture(self.backend)

    def test_rbac_denials_and_row_level_isolation_with_audit(self):
        no_permission = Actor(name="no-permission", permissions=frozenset(), sensitive=True)
        denied = self.backend.request("master.query", {"kind": "measures"}, no_permission)
        self.assertEqual(denied["error"]["category"], "permission-denied")
        not_sensitive = Actor(name="plain", permissions=frozenset({"version.freeze"}), sensitive=False)
        sensitive = self.backend.request("version.freeze", {"version_key": "result:x"}, not_sensitive)
        self.assertEqual(sensitive["error"]["category"], "permission-denied")
        wrong_region = Actor(name="other-region", permissions=frozenset(SEMANTIC_ACTIONS), regions=frozenset({"其他大区"}), brands=frozenset({"品牌-样例"}), sensitive=True)
        isolated = self.backend.request("forecast.start", {
            "measure_type": "retail", "level": "车型款", "horizon": "1m",
            "region": "大区-样例", "brand": "品牌-样例", "assumptions": "机制夹具假设说明",
        }, wrong_region)
        self.assertEqual(isolated["error"]["category"], "permission-denied")
        events = [row for row in self.backend.authz.query_audit({"event": "permission-denied"})]
        self.assertGreaterEqual(len(events), 3)
        for row in events:
            self.assertIn("operator", row)
            self.assertIn("time", row)
            self.assertIn("object", row)
            self.assertIn("result", row)

    def test_full_audit_event_list_queryable(self):
        started = self.backend.request("forecast.start", {
            "measure_type": "retail", "level": "车型款", "horizon": "1m",
            "region": "大区-样例", "brand": "品牌-样例", "assumptions": "机制夹具假设说明",
        }, self.actor)
        tid = started["data"]["task_id"]
        self.backend.forecast.run(tid, self.actor, {"attempts": [{"version_key": "result:g1"}]})
        result = self.backend.request("results.audit", {}, self.actor)
        self.assertTrue(result["ok"])
        names = {row["event"] for row in result["data"]}
        for expected in ("source-config-change", "batch-ingest", "quality-report", "feature-register", "model-register", "forecast-start", "result-write"):
            self.assertIn(expected, names)
        for row in result["data"]:
            self.assertIn(row["result"], ("通过", "不通过", "失败", "登记", "已注册", "待执行", "成功", "拒绝", "审批通过", "告警记录", "配置登记"))

    def test_config_triple_and_unfilled_judgement(self):
        configs = self.backend.master.configs()
        self.assertEqual(len(configs), len(UNFILLED_CONFIG_KEYS))
        for row in configs:
            self.assertIsNone(row["value"])
            self.assertIsNone(row["source"])
            self.assertEqual(row["status"], "未回填")
            self.assertFalse(row["judgement_enabled"])
            self.assertEqual(row["judgement_note"], JUDGEMENT_DISABLED)
        view = self.backend.master.judgement("deviation_alert_threshold")
        self.assertFalse(view["judgement_enabled"])
        self.assertIsNone(view["value"])
        self.assertEqual(view["note"], JUDGEMENT_DISABLED)
        with self.assertRaises(BackendError):
            self.backend.master.configure({"key": "bias_tolerance", "target_state": "生效"}, self.actor)
        filled = self.backend.master.configure(
            {"key": "bias_tolerance", "target_state": "已回填（来源可追溯）", "value": "机制夹具标注值", "source": FIXTURE_SOURCE},
            self.actor,
        )
        self.assertEqual(filled["status"], "已回填（来源可追溯）")
        self.assertEqual(filled["source"], FIXTURE_SOURCE)
        self.assertIsNone(filled["effective_time"])
        self.assertTrue(any(row["event"] == "config-change" for row in self.backend.authz.query_audit()))

    def test_no_unverified_numeric_values_in_default_configs_or_conversion(self):
        for row in self.backend.master.configs():
            self.assertNotIsInstance(row["value"], (int, float))
        conversion = self.backend.master.measure_dictionary()["conversion"]
        self.assertFalse(conversion["enabled"])
        self.assertIsNone(conversion["coefficient"])
        self.assertEqual(conversion["status"], "未双签")
        with self.assertRaises(BackendError):
            self.backend.master.enable_conversion({"source": FIXTURE_SOURCE}, self.actor)
        self.assertEqual(self.backend.master.measure_dictionary()["conversion"]["coefficient"], None)

    def test_observability_five_kinds_from_real_chains(self):
        """BR-08：五类监控记录由真实链路产生，不手工 monitor.record 自证。"""
        kinds = self.backend.monitor.kinds()
        self.assertEqual(set(kinds), {"ingest-task", "feature-drift", "model-accuracy", "api-latency", "failure-rate"})
        self.backend.request("master.query", {"kind": "measures"}, self.actor)  # api-latency
        failed = self.backend.request("forecast.start", {"measure_type": "unknown"}, self.actor)
        self.assertFalse(failed["ok"])  # failure-rate（分派异常路径）
        self.backend.features.record_drift({"feature_id": "fixture-feature-1", "detail": "机制检查"}, self.actor)
        self.backend.request("results.backtest-report", {"build": True, "report_id": "obs-report"}, self.actor)
        self.backend.configure_source(
            "obs-source",
            {"kind": "records", "measure_type": "retail", "data_version": "fixture-data-v1",
             "records": [dict(SAMPLE_FACTS[0], period="2026-12")]},
            self.actor,
        )
        self.backend.ingest({"source_id": "obs-source", "batch_id": "obs-b1", "mode": "full"}, self.actor)
        rows = self.backend.monitor.records()
        self.assertTrue(all(kind in {row["kind"] for row in rows} for kind in kinds))
        self.assertTrue(any(row.get("alert") for row in rows))
        self.assertTrue(all("量化界" in row.get("note", "") or row.get("alert") for row in rows))

    def test_demo_fixture_is_explicitly_gated_and_labeled(self):
        self.assertIsNone(create_backend().demo_fixture())
        enabled = create_backend(fixture_enabled=True).demo_fixture()
        self.assertEqual(enabled["source"], FIXTURE_SOURCE)
        self.assertEqual(enabled["version"], FIXTURE_VERSION)
        self.assertEqual(enabled["mode"], "demo-fixture")
        self.assertIn("非真实业务数据", enabled["label"])
        self.assertIn("不用于验收", enabled["note"] + enabled["label"])
        self.assertTrue(set(CAPABILITY_TOKENS) <= set(fixture_actor().permissions))

    def test_checkout_name_and_banned_strings_only(self):
        """BR-08：本用例只做检出目录名与禁用串检查；跨仓库落位由 test_review_regressions.py 独立核对。"""
        import os

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.assertTrue(os.path.basename(root) == "carsell_app")
        for current, _dirs, files in os.walk(root):
            if ".git" in current or "__pycache__" in current or os.path.basename(current) == "tests":
                continue
            for name in files:
                if not name.endswith(".py"):
                    continue
                with open(os.path.join(current, name), encoding="utf-8") as handle:
                    text = handle.read()
                for banned in ("GH_TOKEN", "GITHUB_TOKEN", "AGENTFLOW_GIT_TOKEN", "Authorization: Bearer"):
                    self.assertNotIn(banned, text, f"{name}: {banned}")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
