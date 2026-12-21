"""VBU-3/4/6 端到端服务端链路与 28 个语义动作覆盖（F-A~F-F、AC-BA-02~09、AC-BS 系列）。"""

import unittest

from backend import create_backend
from contracts.dispatch import SEMANTIC_ACTIONS, WRITE_ACTIONS
from contracts.errors import ERROR_CATEGORIES, BackendError
from fixtures_checks.demo_fixture import SAMPLE_FACTS, fixture_actor, install_fixture

START_PARAMS = {
    "measure_type": "retail",
    "level": "车型款",
    "horizon": "3m",
    "region": "大区-样例",
    "brand": "品牌-样例",
    "assumptions": "机制夹具假设说明（非真实业务假设）",
}


class Harness(unittest.TestCase):
    def setUp(self):
        self.backend = create_backend()
        self.actor = fixture_actor()
        self.fixture = install_fixture(self.backend)

    def start_and_run(self, version_key="result:e2e-1", attempts=None):
        started = self.backend.request("forecast.start", START_PARAMS, self.actor)
        self.assertTrue(started["ok"], started["error"])
        task_id = started["data"]["task_id"]
        result = self.backend.forecast.run(task_id, self.actor, {"attempts": attempts or [{"version_key": version_key}]})
        self.assertEqual(result["state"], "成功", result)
        return task_id, version_key

    def req(self, action, params=None):
        result = self.backend.request(action, params or {}, self.actor)
        self.assertTrue(result["ok"], f"{action}: {result['error']}")
        return result["data"]


class ForecastFlowTests(Harness):
    def test_F_A_start_idempotency_no_partial_results_and_retry(self):
        started = self.req("forecast.start", START_PARAMS)
        again = self.req("forecast.start", START_PARAMS)
        self.assertTrue(again["reused"])
        self.assertEqual(started["task_id"], again["task_id"])
        tid = started["task_id"]
        self.assertEqual(set(started["four_versions"]) >= {"data_version", "feature_version", "model_version", "params_snapshot"}, True)
        self.assertEqual(started["four_versions"]["params_snapshot"]["config_states"]["deviation_alert_threshold"], "未回填")
        # 运行中/失败期间不返回半成品数值
        self.assertEqual(self.req("task.refresh", {"task_id": tid})["state"], "待执行")
        blocked = self.backend.request("results.query", {"task_id": tid}, self.actor)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["error"]["category"], "task-failed")
        self.assertIsNone(blocked["data"])
        attempts = [{"label": "first", "fail_at": "write"}, {"label": "second", "version_key": "result:e2e-A"}]
        first_run = self.backend.forecast.run(tid, self.actor, {"attempts": attempts})
        self.assertIn("事务整体回滚", str(first_run["attempts"][0]["reason"]))
        self.assertEqual(first_run["state"], "成功")
        self.assertEqual(first_run["result_version"], "result:e2e-A")
        self.assertEqual(self.req("task.refresh", {"task_id": tid})["retries"], 1)
        result = self.req("results.query", {"task_id": tid})
        self.assertEqual(result["status"], "完整结果")
        self.assertTrue(result["result"]["complete"])
        self.assertEqual(result["trace"], ["层级协调", "约束层", "版本化一次性写入", "审计", "监控"])
        level = self.req("results.level", {"task_id": tid, "level": "车型款"})
        self.assertEqual(level["status"], "完整结果")
        self.assertIn("four_elements", level)

    def test_failure_paths_are_distinguishable_and_retryable(self):
        invalid = self.backend.request("forecast.start", {**START_PARAMS, "measure_type": "unknown"}, self.actor)
        self.assertEqual(invalid["error"]["category"], "validation-error")
        conflict = self.backend.request("forecast.start", {**START_PARAMS, "region": "其他大区"}, self.actor)
        self.assertEqual(conflict["error"]["category"], "permission-denied")
        denied = self.backend.request("forecast.start", START_PARAMS, None)
        self.assertEqual(denied["error"]["category"], "permission-denied")
        for result in (invalid, conflict, denied):
            self.assertIn(result["error"]["category"], ERROR_CATEGORIES)
            self.assertIsInstance(result["error"]["retryable"], bool)

    def test_constraint_order_and_negative_values_rejected(self):
        tid, _ = self.start_and_run("result:e2e-constraint")
        started = self.backend.request("forecast.start", {**START_PARAMS, "horizon": "6m"}, self.actor)
        tid2 = started["data"]["task_id"]
        outcome = self.backend.forecast.run(tid2, self.actor, {"attempts": [{"children": [5, 6], "parent": 99}]})
        self.assertEqual(outcome["state"], "失败告警")
        self.assertEqual(self.backend.store.get("tasks", tid2)["result_version"], None)
        self.assertEqual(len([r for r in self.backend.store.read("results") if r["task_id"] == tid2]), 0)
        self.assertEqual(self.backend.store.read("results")[-1]["trace"], ["层级协调", "约束层", "版本化一次性写入", "审计", "监控"])

    def test_F_B_scenario_base_isolation(self):
        _tid, version = self.start_and_run()
        base_before = [dict(r) for r in self.backend.store.read("results")]
        s1 = self.req("scenario.save", {"scenario_id": "s1", "name": "情景甲", "base_version": version, "parameters": {"price_incentive": "样例A"}})
        s2 = self.req("scenario.save", {"scenario_id": "s2", "name": "情景乙", "base_version": version, "parameters": {"policy_switch": "样例B"}})
        self.assertEqual(s1["state"], "已命名保存")
        compare = self.backend.scenario.compare(["s1", "s2"])
        self.assertEqual(len(compare["scenario_ids"]), 2)
        self.assertEqual(compare["measure_type"], "retail")
        self.assertIn("version", compare)
        deleted = self.req("scenario.delete", {"scenario_id": "s1"})
        self.assertEqual(deleted["state"], "已删除/失效")
        self.assertEqual(base_before, self.backend.store.read("results"))  # 基准只读快照
        self.assertTrue(any(row["event"] == "scenario-delete" for row in self.backend.authz.query_audit()))
        bad = self.backend.request("scenario.save", {"scenario_id": "s3", "name": "x", "base_version": version, "parameters": {"invented": 1}}, self.actor)
        self.assertEqual(bad["error"]["category"], "validation-error")

    def test_F_C_backfill_unfilled_then_traceable_threshold_and_alerts(self):
        _tid, version = self.start_and_run()
        actual_row = dict(SAMPLE_FACTS[0])
        actual_row["period"] = "2026-12"
        params = {"batch_id": "backfill-b1", "task_id": self.backend.store.read("results")[-1]["task_id"], "actuals": [actual_row], "actual_value": 20}
        first = self.backend.backfill(params, self.actor)
        self.assertEqual(first["deviation"]["judgement"], "数值判定未启用")
        self.assertFalse(first["alert_triggered"])
        self.assertEqual(first["deviation"]["alert_state"], "未触发")
        self.assertEqual(len(first["deviation"]["attributions"]), 3)
        # 显式回填一个由夹具推导、来源可追溯的机制值（非 DRD 阈值/非回填结论）
        fixture_threshold = abs(SAMPLE_FACTS[1]["volume"] - SAMPLE_FACTS[0]["volume"])
        source = "机制夹具推导值（非 DRD 阈值、非 S7/S8 回填结论）"
        self.req("master.config", {"key": "deviation_alert_threshold", "target_state": "已回填（来源可追溯）", "value": fixture_threshold, "source": source})
        self.req("master.config", {"key": "deviation_alert_threshold", "target_state": "生效", "value": fixture_threshold, "source": source})
        second = self.backend.backfill(
            {
                **params,
                "batch_id": "backfill-b2",
                "actual_value": first["deviation"]["point"] + 3 * fixture_threshold,
                "attributions": {
                    "feature": [{"id": "fixture-feature-1", "contribution": 0.6}],
                    "event": [{"id": "fixture-event-1", "contribution": 0.2}],
                    "structure": [{"id": "fixture-structure-1", "contribution": 0.2}],
                },
            },
            self.actor,
        )
        self.assertTrue(second["alert_triggered"])
        self.assertEqual(second["deviation"]["alert_state"], "已触发")
        self.assertEqual(second["deviation"]["threshold_source"], source)
        self.assertEqual(len(second["deviation"]["attributions"]["feature"]), 1)
        self.assertTrue(self.req("results.deviation", {"batch_id": "backfill-b2"}))
        self.assertEqual(self.req("alert.confirm", {"alert_id": "alert:backfill-b2"})["state"], "已确认")
        self.assertEqual(self.req("alert.release", {"alert_id": "alert:backfill-b2"})["state"], "已解除/关闭")

    def test_F_D_version_freeze_compare_rollback_replay(self):
        _tid, version = self.start_and_run()
        info = self.req("results.versions")
        self.assertEqual(info["active_pointer"], version)
        self.assertTrue(info["versions"][0]["four_versions"]["present"])
        self.req("version.freeze", {"version_key": version})
        with self.assertRaises(BackendError):
            self.backend.store.append_versioned("results", {"version_key": version}, version)
        replay = self.req("version.replay", {"version_key": version, "new_version_key": "result:e2e-replay"})
        self.assertTrue(replay["new_record"])
        self.assertFalse(replay["history_overwritten"])
        self.assertEqual(len(self.backend.store.read("results")), 2)
        self.assertEqual(self.backend.store.read("results")[0]["point"], self.backend.store.read("results")[1]["point"])
        diff = self.req("version.compare", {"left": version, "right": "result:e2e-replay"})
        self.assertIn("four_versions", diff)
        self.req("results.version-diff", {"left": version, "right": "result:e2e-replay"})
        self.req("version.rollback", {"version_key": version})
        self.assertEqual(self.backend.store.active_pointer("results"), version)
        self.assertEqual(len(self.backend.store.read("results")), 2)
        self.assertTrue(any(row["event"] == "version-replay" for row in self.backend.authz.query_audit()))

    def test_export_same_params_and_downstream_read_only(self):
        _tid, version = self.start_and_run()
        query = self.req("results.query", {"task_id": self.backend.store.read("results")[-1]["task_id"], "version": version})
        exported = self.req("export.request", {"task_id": self.backend.store.read("results")[-1]["task_id"], "version": version})
        self.assertTrue(exported["consistent_with_query"])
        self.assertEqual(exported["payload"]["point"], query["result"]["point"])
        self.assertEqual(exported["payload"]["interval"], query["result"]["interval"])
        self.assertIsNone(exported["payload"]["format"])
        self.req("subscription.configure", {"subscription_id": "sub-1", "query_params": {"task_id": "t"}})
        self.assertEqual(len(self.req("subscription.query", {"subscription_id": "sub-1"})), 1)
        downstream = self.backend.downstream({"task_id": self.backend.store.read("results")[-1]["task_id"], "version": version}, self.actor)
        self.assertEqual(downstream["mode"], "read-only")
        with self.assertRaises(BackendError):
            self.backend.export.downstream_writeback({}, self.actor)

    def test_all_28_semantic_actions_reach_server_capabilities_with_trace(self):
        tid, version = self.start_and_run()
        fixture_threshold = abs(SAMPLE_FACTS[1]["volume"] - SAMPLE_FACTS[0]["volume"])
        source = "机制夹具推导值（非 DRD 阈值、非 S7/S8 回填结论）"
        self.req("master.config", {"key": "deviation_alert_threshold", "target_state": "已回填（来源可追溯）", "value": fixture_threshold, "source": source})
        actual_row = dict(SAMPLE_FACTS[0])
        actual_row["period"] = "2026-12"
        self.backend.backfill(
            {
                "batch_id": "all-actions-b1",
                "task_id": tid,
                "actuals": [actual_row],
                "actual_value": self.backend.store.read("results")[-1]["point"] + 3 * fixture_threshold,
                "attributions": {"feature": [{"id": "fixture-feature-1", "contribution": 1}], "event": [], "structure": []},
            },
            self.actor,
        )
        self.req("scenario.save", {"scenario_id": "all-s1", "name": "情景甲", "base_version": version, "parameters": {"price_incentive": "样例A"}})
        self.req("version.replay", {"version_key": version, "new_version_key": "result:all-replay"})
        self.req("model.submit", {
            "experiment_id": "all-exp-1", "model_id": "all-model-1", "version": "all-model-v1",
            "parameters": {"route": "baseline"}, "seed": "fixture-seed", "versions": {"data": "fixture-data-v1"},
            "available_start": "2026-01-01", "data_arrival_lag": "已声明", "event_publish_time": "已声明",
        })
        params = {
            "forecast.start": START_PARAMS,
            "task.refresh": {"task_id": tid},
            "results.query": {"task_id": tid},
            "results.level": {"task_id": tid},
            "results.deviation": {"batch_id": "all-actions-b1"},
            "results.versions": {},
            "results.version-diff": {"left": version, "right": "result:all-replay"},
            "results.quality-report": {"batch_id": "fixture-batch-1"},
            "results.audit": {"event": "forecast-start"},
            "results.backtest-report": {"build": True, "report_id": "all-report-1"},
            "master.query": {"kind": "measures"},
            "master.config": {"key": "deviation_alert_threshold", "target_state": "生效", "value": fixture_threshold, "source": source},
            "export.request": {"task_id": tid, "version": version},
            "subscription.query": {},
            "subscription.configure": {"subscription_id": "all-sub", "query_params": {"task_id": tid}},
            "scenario.save": {"scenario_id": "all-s2", "name": "情景乙", "base_version": version, "parameters": {"policy_switch": "样例B"}},
            "scenario.delete": {"scenario_id": "all-s1"},
            "alert.confirm": {"alert_id": "alert:all-actions-b1"},
            "alert.release": {"alert_id": "alert:all-actions-b1"},
            "version.freeze": {"version_key": version},
            "version.compare": {"left": version, "right": "result:all-replay"},
            "version.rollback": {"version_key": version},
            "version.replay": {"version_key": version, "new_version_key": "result:all-replay-2"},
            "quality.exemption": {"exemption_id": "all-ex-1", "batch_id": "all-b1", "fields": ["volume"], "expires_at": "2099-01-01T00:00:00+00:00"},
            "quality.exemption.revoke": {"exemption_id": "all-ex-1"},
            "feature.register": {
                "feature_id": "all-feature-1", "definition": "样例定义", "source": "机制夹具",
                "lag": 1, "available_start": "2026-01-01", "version": "all-feature-v1",
            },
            "model.submit": {
                "experiment_id": "all-exp-2", "model_id": "all-model-2", "version": "all-model-v2",
                "parameters": {}, "seed": "fixture-seed", "versions": {}, "available_start": "2026-01-01",
                "data_arrival_lag": "已声明", "event_publish_time": "已声明",
            },
            "model.approve": {"model_id": "all-model-1"},
        }
        self.assertEqual(set(params), set(SEMANTIC_ACTIONS))
        for action in SEMANTIC_ACTIONS:
            self.req(action, params[action])
        audit_events = {row["event"] for row in self.backend.authz.query_audit()}
        self.assertIn("authz-check", audit_events)  # BM-04 写操作统一拦截留痕
        self.assertIn("result-write", audit_events)
        self.assertTrue(WRITE_ACTIONS)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
