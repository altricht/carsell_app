"""后端服务构件行为检查（BSC/BAPI/BIV/BAC 落点；非上游 BAC 用例执行记录）。"""

import unittest

from carsell_app import context as ctx
from carsell_app.errors import ERROR_CATEGORIES, ServiceError
from carsell_app.interfaces import dispatch
from carsell_app.service import BackendService
from carsell_app.store import grain_key

CONFIG = {
    "actors": {
        "analyst": {
            "capabilities": ["ingest", "submit", "read", "export", "backfill", "operate"],
            "scope": {},
        }
    }
}


def new_service():
    return BackendService(config=CONFIG)


def fact(measure="retail", volume=100, **overrides):
    record = {
        "date": "2026-01", "model_sku_id": "SKU-1", "region_code": "CN",
        "channel_type": "dealer", "measure_type": measure, "volume": volume,
    }
    record.update(overrides)
    return record


def ingest_payload(records, **overrides):
    payload = {"source_id": "source-a", "arrived_at": "2026-01-31T00:00:00Z",
               "records": records, "task_key": overrides.pop("task_key", "task-1")}
    payload.update(overrides)
    return payload


class BaseAndBoundaryTests(unittest.TestCase):
    def test_reuses_existing_base_pieces(self):
        service = new_service()
        self.assertEqual(set(service.base.measures.MEASURE_TYPES),
                         {"wholesale", "retail", "insurance", "delivery", "order", "export"})
        self.assertTrue(callable(service.base.metrics.wape))
        self.assertTrue(callable(service.base.baseline.rolling_origin_splits))

    def test_error_categories_are_the_six_existing_ones(self):
        self.assertEqual(len(ERROR_CATEGORIES), 6)
        with self.assertRaises(ValueError):
            ServiceError("新错误类别", "x")

    def test_dispatch_rejects_unknown_interface(self):
        with self.assertRaises(ServiceError) as caught:
            dispatch(new_service(), "BAPI-99")
        self.assertEqual(caught.exception.category, "参数/口径校验拒绝")

    def test_unified_permission_denial_writes_audit(self):
        service = new_service()
        with self.assertRaises(ServiceError) as caught:
            service.ingest("nobody", ingest_payload([fact()]))
        self.assertEqual(caught.exception.category, "权限拒绝")
        self.assertIn("待回填", caught.exception.reason)
        self.assertEqual(service.store.monitor["permission_denials"], 1)
        self.assertEqual(len(service.store.audit), 1)
        self.assertEqual(service.store.audit[0]["result"], "denied")

    def test_region_scope_isolation(self):
        config = {"actors": {"a": {"capabilities": ["read"],
                                   "scope": {"regions": ["CN"]}}}}
        service = BackendService(config=config)
        self.assertTrue(service.dictionary("a", {"region_code": "CN"})["read_only"])
        with self.assertRaises(ServiceError):
            service.dictionary("a", {"region_code": "EU"})


class DictionaryTests(unittest.TestCase):
    def test_labels_align_measure_labels(self):
        service = new_service()
        result = service.dictionary("analyst")
        expected = service.base.measures.MEASURE_LABELS
        self.assertEqual({item["id"]: item["label"] for item in result["measure_types"]}, expected)
        self.assertIsNone(result["dictionary_version"])
        self.assertEqual(result["conversion"]["status"], ctx.PENDING_FILL)
        self.assertIsNone(result["conversion"]["coefficient"])
        self.assertTrue(result["read_only"])
        self.assertIsNone(result["hierarchy_levels"]["city_level_enabled"])


class IngestionTests(unittest.TestCase):
    def test_cross_measure_mix_rejected_by_single_measure_guard(self):
        service = new_service()
        with self.assertRaises(ServiceError) as caught:
            service.ingest("analyst", ingest_payload([fact("retail"), fact("wholesale")]))
        self.assertEqual(caught.exception.category, "参数/口径校验拒绝")
        self.assertIn("口径守卫", caught.exception.reason)
        self.assertEqual(service.store.facts, {})

    def test_quality_gate_quarantines_dirty_record(self):
        service = new_service()
        result = service.ingest("analyst", ingest_payload([fact(volume=-1)]))
        report = result["quality_report"]
        self.assertFalse(report["gate_passed"])
        self.assertEqual(report["quarantined"], 1)
        self.assertGreater(report["rules"]["异常检测"], 0)
        self.assertEqual(result["task"]["sm03"][-2:], ["failed", "retrying"])
        self.assertIsNone(result["task"].get("data_version"))
        self.assertEqual(service.store.facts, {})
        self.assertEqual(len(service.store.quarantine), 1)
        self.assertEqual(service.store.monitor["quality_gate_failed"], 1)

    def test_missing_required_field_is_quarantined(self):
        service = new_service()
        record = fact()
        del record["region_code"]
        result = service.ingest("analyst", ingest_payload([record]))
        self.assertGreater(result["quality_report"]["rules"]["完整性"], 0)
        self.assertFalse(result["quality_report"]["gate_passed"])

    def test_good_batch_registers_facts_and_data_version(self):
        service = new_service()
        result = service.ingest("analyst", ingest_payload([fact(), fact(date="2026-02")]))
        self.assertTrue(result["quality_report"]["gate_passed"])
        self.assertEqual(result["task"]["sm03"], ["scheduled", "running", "succeeded"])
        self.assertEqual(len(service.store.facts), 2)
        self.assertEqual(service.store.version_slots["data"], result["task"]["data_version"])
        snapshot = service.store.versions[result["task"]["data_version"]]
        self.assertEqual(snapshot["operator"], "analyst")
        self.assertIn("generated_at", snapshot)
        self.assertIsNone(snapshot["seed"])

    def test_idempotent_task_and_no_duplicate_facts_on_rerun(self):
        service = new_service()
        first = service.ingest("analyst", ingest_payload([fact()]))
        second = service.ingest("analyst", ingest_payload([fact()]))
        self.assertTrue(second["idempotent"])
        self.assertEqual(second["task"]["task_id"], first["task"]["task_id"])
        self.assertEqual(len(service.store.ingestion_tasks), 1)
        rerun = service.ingest("analyst", ingest_payload([fact()], task_key="task-2"))
        self.assertEqual(len(service.store.facts), 1)
        self.assertGreater(rerun["quality_report"]["rules"]["唯一性"], 0)
        self.assertFalse(rerun["quality_report"]["gate_passed"])

    def test_exemption_requires_reason_text(self):
        service = new_service()
        with self.assertRaises(ServiceError) as caught:
            service.ingest("analyst", ingest_payload([fact(volume=-1)],
                                                    exemptions=[{"record": fact(volume=-1)}]))
        self.assertEqual(caught.exception.category, "参数/口径校验拒绝")

    def test_exemption_registration_does_not_release_quarantine(self):
        service = new_service()
        result = service.ingest("analyst", ingest_payload(
            [fact(volume=-1)], exemptions=[{"record": fact(volume=-1), "reason": "S3 实测待补"}]))
        self.assertEqual(len(service.store.exemptions), 1)
        self.assertEqual(service.store.exemptions[0]["reason"], "S3 实测待补")
        self.assertEqual(len(service.store.quarantine), 1)
        self.assertFalse(result["quality_report"]["gate_passed"])

    def test_grain_key_is_five_part_primary_key(self):
        self.assertEqual(len(grain_key(fact())), 5)
        self.assertEqual(grain_key(fact()), grain_key(fact(volume=999)))


class PredictionTests(unittest.TestCase):
    def test_missing_prerequisites_returns_gap_list_without_partial_writes(self):
        service = new_service()
        result = service.submit_prediction("analyst", {"idempotency_key": "k-1"})
        task = result["task"]
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["error_category"], "前置版本缺失")
        self.assertIn("数据版本", task["missing_items"])
        self.assertIn("模型版本", task["missing_items"])
        self.assertEqual(service.store.results, {})
        self.assertEqual(task["sm01"][-1], "failed")

    def test_idempotency_key_does_not_create_second_task(self):
        service = new_service()
        first = service.submit_prediction("analyst", {"idempotency_key": "k-1"})
        second = service.submit_prediction("analyst", {"idempotency_key": "k-1"})
        self.assertTrue(second["idempotent"])
        self.assertEqual(len(service.store.prediction_tasks), 1)
        self.assertEqual(first["task"]["task_id"], second["task"]["task_id"])

    def test_invalid_measure_rejected(self):
        service = new_service()
        with self.assertRaises(ServiceError) as caught:
            service.submit_prediction("analyst", {"idempotency_key": "k", "measure_type": "unknown"})
        self.assertEqual(caught.exception.category, "参数/口径校验拒绝")

    def test_validating_gate_blocks_publication_without_speculative_values(self):
        service = new_service()
        service.ingest("analyst", ingest_payload([fact()]))
        service.register_feature("analyst", {"name": "f1", "definition": "d", "source": "s",
                                             "lag": 1, "available_from": "2025-01"})
        service.store.register_version("model", "analyst")
        service.store.register_version("param", "analyst")
        result = service.submit_prediction("analyst", {"idempotency_key": "k",
                                                       "measure_type": "retail", "horizon": 3})
        task = result["task"]
        self.assertIn("validating", task["sm01"])
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["error_category"], "待回填数值不可判定")
        self.assertEqual(task["missing_items"], list(ctx.PUBLICATION_FIELDS))
        self.assertEqual(service.store.results, {})
        self.assertIn("不参与判定", [c["status"] for c in result["hierarchy_report"]["constraints"]])


class ResultAndExportTests(unittest.TestCase):
    def test_result_query_supplies_empty_context_and_six_injections(self):
        service = new_service()
        result = service.get_result("analyst")
        self.assertTrue(result["read_only"])
        self.assertEqual(result["context"]["missing_items"], ["已发布结果版本"])
        self.assertIsNone(result["context"]["point"])
        self.assertEqual(len(result["injections"]), 6)
        self.assertTrue(result["injections"]["__CARSELL_ACTIONS__"]["submit"]["available"] is False)
        self.assertIsNone(result["injections"]["__CARSELL_EXPORT_CONTEXT__"])

    def test_export_is_blocked_with_field_list_in_pending_state(self):
        service = new_service()
        result = service.export("analyst")
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["comparison"]["mismatched_fields"], list(ctx.COMPARE_FIELDS))
        self.assertEqual(result["subscription"]["status"], "blocked")
        self.assertEqual(service.store.monitor["exports_blocked"], 1)
        self.assertNotIn("payload", result)

    def test_integration_is_read_only_and_rejects_downstream_write(self):
        service = new_service()
        result = service.integration("analyst")
        self.assertEqual(len(result["interfaces"]), 7)
        self.assertFalse(any(item["write_to_downstream"] for item in result["interfaces"]))
        with self.assertRaises(ServiceError) as caught:
            service.integration("analyst", {"write_to_downstream": True})
        self.assertEqual(caught.exception.category, "参数/口径校验拒绝")


class BackfillTests(unittest.TestCase):
    def test_backfill_is_idempotent_and_pending_judgement(self):
        service = new_service()
        # 关联版本必须是四版本快照中心中真实登记的版本（RM-06 回归后的夹具对齐）
        snapshot = service.store.register_version("data", "analyst")
        payload = dict(fact(), version_id=snapshot["version_id"])
        first = service.backfill("analyst", payload)
        second = service.backfill("analyst", payload)
        self.assertTrue(second["idempotent"])
        self.assertEqual(first["backfill"]["deviation_status"], ctx.PENDING_JUDGEMENT)
        self.assertIsNone(first["backfill"]["alert_level"])
        self.assertEqual(len(service.store.backfills), 1)
        self.assertIn("metadata", first["backfill"]["attribution"])

    def test_backfill_requires_grain_and_version(self):
        service = new_service()
        with self.assertRaises(ServiceError) as caught:
            service.backfill("analyst", {"volume": 1})
        self.assertEqual(caught.exception.category, "参数/口径校验拒绝")
        self.assertIn("version_id", caught.exception.missing_items)


class FeatureAndBacktestTests(unittest.TestCase):
    def test_feature_registry_requires_metadata(self):
        service = new_service()
        with self.assertRaises(ServiceError) as caught:
            service.register_feature("analyst", {"name": "f"})
        self.assertEqual(caught.exception.category, "参数/口径校验拒绝")
        self.assertIn("available_from", caught.exception.missing_items)

    def test_feature_registry_sets_feature_version(self):
        service = new_service()
        result = service.register_feature("analyst", {
            "name": "f1", "definition": "d", "source": "s", "lag": 1,
            "available_from": "2025-01"})
        self.assertEqual(service.store.version_slots["feature"], result["feature_version"])
        self.assertEqual(result["feature"]["drift_status"], ctx.PENDING_JUDGEMENT)
        self.assertFalse(result["feature"]["whitelisted"])

    def test_rolling_origin_reuses_base_and_reports_no_thresholds(self):
        service = new_service()
        series = list(range(10, 18))
        result = service.rolling_origin_report("analyst", {"series": series,
                                                           "min_train": 3, "horizon": 2})
        self.assertEqual(result["split_count"], 4)
        self.assertEqual(result["thresholds"], ctx.PENDING_FILL)
        self.assertEqual(result["metrics"], {})
        with_forecast = service.rolling_origin_report("analyst", {
            "series": series, "min_train": 3, "horizon": 2,
            "forecast": [0] * 8})
        self.assertIn("wape", with_forecast["metrics"])


class VersionAndScenarioTests(unittest.TestCase):
    def test_scenario_requires_published_baseline(self):
        service = new_service()
        with self.assertRaises(ServiceError) as caught:
            service.create_scenario("analyst", {"baseline_version_id": "ver-1"})
        self.assertEqual(caught.exception.category, "前置版本缺失")
        self.assertEqual(service.store.scenarios, {})

    def test_freeze_is_immutable_and_rollback_references_history(self):
        service = new_service()
        snapshot = service.store.register_version("data", "analyst")
        service.freeze_version("analyst", {"version_id": snapshot["version_id"]})
        self.assertEqual(snapshot["sm02"], "frozen")
        with self.assertRaises(ServiceError) as caught:
            service.freeze_version("analyst", {"version_id": snapshot["version_id"]})
        self.assertEqual(caught.exception.category, "参数/口径校验拒绝")
        rollback = service.rollback_version("analyst", {"version_id": snapshot["version_id"]})
        self.assertEqual(rollback["referenced_version_id"], snapshot["version_id"])
        self.assertEqual(snapshot["sm02"], "superseded")
        self.assertNotEqual(rollback["new_version_id"], snapshot["version_id"])

    def test_replay_marks_missing_four_versions_as_not_reproducible(self):
        service = new_service()
        snapshot = service.store.register_version("data", "analyst")
        result = service.replay("analyst", {"version_id": snapshot["version_id"]})
        self.assertFalse(result["reproducible"])
        self.assertIn("不可复现", result["reason"])
        for kind in ("model", "param", "feature"):
            service.store.register_version(kind, "analyst")
        complete = service.store.register_version("data", "analyst")
        self.assertTrue(service.replay("analyst", {"version_id": complete["version_id"]})["reproducible"])

    def test_scenario_comparison_keeps_baseline_unmodified(self):
        service = new_service()
        baseline = ctx.empty_context()
        service.store.results["ver-pub"] = baseline
        first = service.create_scenario("analyst", {"baseline_version_id": "ver-pub",
                                                    "name": "情景A"})
        second = service.create_scenario("analyst", {"baseline_version_id": "ver-pub",
                                                     "name": "情景B"})
        self.assertTrue(first["baseline_unmodified"])
        comparison = service.compare_scenarios("analyst", {"scenario_ids": [
            first["scenario"]["scenario_id"], second["scenario"]["scenario_id"]]})
        self.assertEqual(comparison["count"], 2)
        self.assertTrue(comparison["same_baseline"])
        self.assertEqual(comparison["per_level_diff"], ctx.PENDING_FILL)
        self.assertEqual(service.store.results["ver-pub"], baseline)


class ObservabilityTests(unittest.TestCase):
    def test_monitor_and_config_have_no_thresholds(self):
        service = new_service()
        service.get_result("analyst")
        result = service.observability("analyst")
        self.assertIsNone(result["alert_thresholds"])
        self.assertEqual(len(result["monitor_items"]), 8)
        self.assertIsNone(result["config"]["version"])
        self.assertGreater(result["monitor"]["permission_checks"], 0)


if __name__ == "__main__":
    unittest.main()
