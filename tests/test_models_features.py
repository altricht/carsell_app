"""VBU-6 一致性、可复现、建模路线、分层报告与协调组件可替换（AC-BD-06、AC-BS-03/04/06）。"""

import unittest

from backend import create_backend
from contracts.errors import BackendError
from fixtures_checks.demo_fixture import FIXTURE_SOURCE, fixture_actor, install_fixture
from models.reconcile_constraints import CONSTRAINT_ORDER, BottomUpReconciler, Reconciler
from models.training_backtest import (
    MODEL_LAYERS,
    STRATA,
    STRESS_WINDOWS,
    LayerRoute,
    ModelLayer,
    TrainingBacktest,
    rolling_origin_splits,
    wape,
)
from services.forecast import ForecastService


class ModelFeatureTests(unittest.TestCase):
    def setUp(self):
        self.backend = create_backend()
        self.actor = fixture_actor()
        self.fixture = install_fixture(self.backend)

    def test_rolling_origin_no_random_split_and_stress_windows(self):
        timeline = list(range(10))
        splits = rolling_origin_splits(timeline, [3, 5, 8])
        self.assertEqual([row["origin"] for row in splits], [3, 5, 8])
        for row in splits:
            self.assertEqual(row["train"], timeline[: row["origin"]])
            self.assertTrue(set(row["test"]).isdisjoint(set(row["train"])))
        with self.assertRaises(BackendError):
            rolling_origin_splits(timeline, [5, 3])
        with self.assertRaises(BackendError):
            rolling_origin_splits(timeline, [0, 5])
        self.assertEqual(len(STRESS_WINDOWS), 3)
        described = self.backend.training.describe()
        self.assertEqual(len(described["layers"]), len(MODEL_LAYERS))
        self.assertEqual(described["split"], "滚动原点")
        self.assertEqual(described["stress_windows"], list(STRESS_WINDOWS))

    def test_experiment_record_declares_availability_lag_and_seed(self):
        rows = self.backend.store.read("experiments")
        self.assertTrue(rows)
        for row in rows:
            self.assertIn("seed", row)
            self.assertIn("parameters", row)
            self.assertIn("versions", row)
            self.assertIn("available_start", row)
            self.assertIn("data_arrival_lag", row)
            self.assertIn("event_publish_time", row)
            self.assertEqual(row["stress_windows"], list(STRESS_WINDOWS))

    def test_six_layer_route_replaceable(self):
        route = self.backend.training.route
        self.assertEqual(len(route.describe()), 6)
        self.assertTrue(all(row["replaceable"] for row in route.describe()))

        class CustomLayer(ModelLayer):
            name = "机制夹具替换层"

            def run(self, payload, context=None):
                return payload

        route.replace(1, CustomLayer())
        self.assertEqual(route.describe()[1]["impl"], "机制夹具替换层")
        self.assertIn("机制夹具替换层", route.predict({"history": [1, 2, 3]})["layers"])

    def test_reconciler_replaceable_without_changing_forecast_service(self):
        class Alternative(Reconciler):
            name = "alternative"

            def reconcile(self, values, context=None):
                return {"values": values, "consistent": True, "judgement": "机制夹具替换实现", "reconciler": self.name}

            def check_consistency(self, children, parent, tolerance=None):
                return {"consistent": True, "judgement": "机制夹具替换实现"}

        self.backend.constraints.replace_reconciler(Alternative())
        self.assertEqual(self.backend.constraints.reconciler.name, "alternative")
        started = self.backend.request("forecast.start", {
            "measure_type": "retail", "level": "车型款", "horizon": "1m",
            "region": "大区-样例", "brand": "品牌-样例", "assumptions": "机制夹具假设说明",
        }, self.actor)
        tid = started["data"]["task_id"]
        outcome = self.backend.forecast.run(tid, self.actor, {"attempts": [{"children": [6, 7], "parent": 13}]})
        self.assertEqual(outcome["state"], "成功")
        self.assertEqual(self.backend.store.read("results")[-1]["reconciler"], "alternative")
        self.assertIsInstance(self.backend.forecast, ForecastService)
        self.assertEqual(list(CONSTRAINT_ORDER), ["层级协调", "约束层", "版本化一次性写入", "审计", "监控"])

    def test_constraint_layer_capacity_nonnegative_hierarchy_and_measure_isolation(self):
        layer = self.backend.constraints
        capped = layer.apply({"values": {"point": 50, "p10": 40, "p50": 50, "p90": 60}}, {"capacity_limit": 45})
        self.assertEqual(capped["values"]["point"], 45)
        self.assertIn("产能封顶：point", capped["applied"])
        negative = layer.apply({"values": {"point": -1}}, {})
        self.assertTrue(any("非负" in row for row in negative["violations"]))
        hierarchy = layer.apply({"values": {"children": [5, 6], "parent": 99}}, {})
        self.assertTrue(any("层级一致性" in row for row in hierarchy["violations"]))
        isolated = layer.apply({"values": {"point": 10}}, {"items": [{"measure_type": "retail"}, {"measure_type": "wholesale"}]})
        self.assertTrue(any("口径隔离" in row for row in isolated["violations"]))
        unfilled_tolerance = BottomUpReconciler().check_consistency([1], 2)
        self.assertEqual(unfilled_tolerance["judgement"], "数值判定未启用")

    def test_backtest_report_four_strata_cold_start_and_no_verdict(self):
        report = self.backend.training.build_report("report-1", {"长历史稳定车型": {"actual": [10, 12], "forecast": [11, 12]}})
        self.assertEqual(set(report["strata"]), set(STRATA))
        self.assertTrue(report["cold_start"]["separate_conclusion"])
        self.assertEqual(report["primary_metric"], "wape")
        self.assertIn("pinball_loss", report["metrics"])
        self.assertIn("baseline_improvement", report["metrics"])
        self.assertNotIn("verdict", report)
        self.assertNotIn("达标结论", report)
        self.assertIn("不做阈值达标/不达标结论", report["note"])
        self.assertIsNone(wape([], []))
        queried = self.backend.request("results.backtest-report", {"report_id": "report-1"}, self.actor)
        self.assertTrue(queried["ok"])
        self.assertEqual(len(queried["data"]), 1)

    def test_feature_metadata_offline_online_consistency_and_drift(self):
        features = self.backend.features.all()
        self.assertTrue(features)
        for row in features:
            for field in ("feature_id", "definition", "source", "lag", "available_start", "version", "whitelist_status"):
                self.assertIn(field, row)
            self.assertIn("待调研确认", row["whitelist_status"])
        consistent = self.backend.features.check_offline_online({"a": 1}, {"a": 1}, self.actor)
        self.assertTrue(consistent["consistent"])
        drift = self.backend.features.check_offline_online({"a": 1}, {"a": 2}, self.actor)
        self.assertFalse(drift["consistent"])
        self.assertTrue(self.backend.features.drift_records())
        self.assertTrue(any(row["kind"] == "feature-drift" for row in self.backend.monitor.records("feature-drift")))

    def test_model_registry_approval_gate(self):
        from governance.authz_audit import Actor

        self.backend.training.submit({
            "experiment_id": "exp-2", "model_id": "model-2", "version": "model-v2",
            "parameters": {}, "seed": "s", "versions": {}, "available_start": "2026-01-01",
            "data_arrival_lag": "已声明", "event_publish_time": "已声明",
        }, self.actor)
        weak = Actor(name="weak", permissions=frozenset({"model.approve"}), sensitive=False)
        denied = self.backend.request("model.approve", {"model_id": "model-2"}, weak)
        self.assertEqual(denied["error"]["category"], "permission-denied")
        approved = self.backend.request("model.approve", {"model_id": "model-2"}, self.actor)
        self.assertTrue(approved["ok"])
        self.assertEqual(approved["data"]["state"], "可上线")
        self.assertIsNotNone(self.backend.training.approved_model_version())

    def test_metrics_have_no_builtin_acceptance_threshold(self):
        self.assertAlmostEqual(wape([10, 20], [12, 18]), 4 / 30)
        self.assertIsNone(wape([0, 0], [1, 1]))
        self.assertIsInstance(TrainingBacktest, type)
        self.assertIsInstance(LayerRoute(), LayerRoute)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
