"""评审缺陷的可执行回归场景（review.md RB-01/RB-02、RM-01/02/03/06/07）。

场景全部使用 ``fixture-*`` 测试夹具字符串构造**两个独立来源**的上下文与事实记录，
不回填任何业务数值、不新增端点 / 状态、不构成 BAC-01~28 的用例执行记录
（requirement.md 6.3、design.md 5.1）。每条场景对应评审中的一项可复现失败。
"""

import copy
import unittest

from carsell_app import context as ctx
from carsell_app.errors import ServiceError
from carsell_app.service import BackendService

ALL = ["ingest", "submit", "read", "export", "backfill", "operate"]


def config(actor="analyst", capabilities=None, scope=None):
    return {"actors": {actor: {"capabilities": capabilities or list(ALL),
                               "scope": scope if scope is not None else {}}}}


def fact(date="2026-01", measure="retail", volume=100, **overrides):
    record = {"date": date, "model_sku_id": "SKU-1", "region_code": "CN",
              "channel_type": "dealer", "measure_type": measure, "volume": volume}
    record.update(overrides)
    return record


def ingest_payload(records, **overrides):
    payload = {"source_id": "source-a", "arrived_at": "2026-01-31T00:00:00Z",
               "records": records}
    payload.update(overrides)
    return payload


def full_context():
    """17 项 COMPARE_FIELDS 全部有值的结果上下文（夹具值，非业务数值）。"""
    value = ctx.empty_context()
    for field in ctx.COMPARE_FIELDS:
        value[field] = "fixture-" + field
    return value


def export_fields(context):
    return {field: copy.deepcopy(context[field]) for field in ctx.COMPARE_FIELDS}


class ExportConsistencyRegression(unittest.TestCase):
    """RB-01 / RM-01：导出与页面必须是两个独立来源且逐字段比对。"""

    def setUp(self):
        self.service = BackendService(config=config())
        self.page = full_context()
        self.service.store.results["ver-fixture"] = copy.deepcopy(self.page)

    def export(self, actor="analyst", export_context=None, **extra):
        payload = {"version_id": "ver-fixture"}
        if export_context is not None:
            payload["export_context"] = export_context
        payload.update(extra)
        return self.service.export(actor, payload)

    def test_all_seventeen_mismatched_export_fields_must_block(self):
        wrong = {field: "WRONG-" + field for field in ctx.COMPARE_FIELDS}
        result = self.export(export_context=wrong)
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["comparison"]["consistent"])
        self.assertEqual(result["comparison"]["mismatched_fields"], list(ctx.COMPARE_FIELDS))
        self.assertNotIn("payload", result)
        self.assertEqual(result["subscription"]["status"], "blocked")
        self.assertEqual(self.service.store.monitor["exports_blocked"], 1)

    def test_single_numeric_field_mismatch_blocks_with_exact_field_list(self):
        fields = export_fields(self.page)
        fields["p50"] = "fixture-other-p50"
        result = self.export(export_context=fields)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["comparison"]["mismatched_fields"], ["p50"])
        self.assertNotIn("payload", result)

    def test_missing_export_context_blocks_with_full_field_list(self):
        result = self.export()
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["comparison"]["mismatched_fields"], list(ctx.COMPARE_FIELDS))
        self.assertNotIn("payload", result)
        self.assertIsNone(result["export_context"])

    def test_complete_match_is_ready_and_injections_carry_full_context(self):
        result = self.export(export_context=export_fields(self.page))
        self.assertEqual(result["status"], "ready")
        self.assertTrue(result["comparison"]["consistent"])
        self.assertEqual(result["payload"], self.page)
        injected = result["injections"]["__CARSELL_EXPORT_CONTEXT__"]
        for field in ctx.COMPARE_FIELDS:
            self.assertIn(field, injected, field)
            self.assertEqual(injected[field], self.page[field], field)
        self.assertEqual(result["subscription"]["status"], "ready")

    def test_injected_permission_matches_the_authorization_used_for_export(self):
        service = BackendService(config=config("exporter", ["export"]))
        service.store.results["ver-fixture"] = full_context()
        result = service.export("exporter", {
            "version_id": "ver-fixture",
            "export_context": export_fields(service.store.results["ver-fixture"]),
        })
        self.assertEqual(result["status"], "ready")
        permission = result["injections"]["__CARSELL_PERMISSIONS__"]
        self.assertTrue(permission["allowed"])
        self.assertEqual(permission["capability"], "export")
        self.assertEqual(permission["denyReason"], "")

    def test_successful_export_leaves_audit_entry(self):
        self.export(export_context=export_fields(self.page))
        self.assertTrue(any(item["operation"] == "export" and item["result"] == "allowed"
                            for item in self.service.store.audit))


class IngestionGuardRegression(unittest.TestCase):
    """RB-02 / RM-03：守卫前置、无部分写入、幂等键与受控重跑。"""

    def setUp(self):
        self.service = BackendService(config=config())

    def assert_no_partial_write(self):
        self.assertEqual(self.service.store.ingestion_tasks, {})
        self.assertEqual(self.service.store.ingestion_idempotency, {})
        self.assertEqual(self.service.store.facts, {})
        self.assertEqual(self.service.store.quality_reports, {})
        self.assertEqual(self.service.store.quarantine, {})
        self.assertEqual(self.service.store.monitor["ingestion_tasks"], 0)
        self.assertEqual(self.service.store.monitor["retries"], 0)
        self.assertEqual(self.service.store.monitor["quality_gate_failed"], 0)
        self.assertEqual(self.service.store.monitor["quarantined_records"], 0)

    def test_guard_rejection_writes_nothing(self):
        with self.assertRaises(ServiceError) as caught:
            self.service.ingest("analyst", ingest_payload([fact(), fact(measure="wholesale")]))
        self.assertEqual(caught.exception.category, "参数/口径校验拒绝")
        self.assertIn("口径守卫", caught.exception.reason)
        self.assert_no_partial_write()

    def test_guard_rejection_with_explicit_task_key_writes_nothing(self):
        with self.assertRaises(ServiceError):
            self.service.ingest("analyst", ingest_payload(
                [fact(), fact(measure="wholesale")], task_key="K"))
        self.assert_no_partial_write()

    def test_default_task_key_does_not_collide_across_batches(self):
        first = self.service.ingest("analyst", ingest_payload([fact()]))
        second = self.service.ingest("analyst", ingest_payload([fact(date="2026-02")]))
        self.assertFalse(first["idempotent"])
        self.assertFalse(second["idempotent"])
        self.assertEqual(len(self.service.store.facts), 2)
        self.assertEqual(len(self.service.store.ingestion_tasks), 2)

    def test_same_key_different_content_is_rejected(self):
        self.service.ingest("analyst", ingest_payload([fact()], task_key="K"))
        with self.assertRaises(ServiceError) as caught:
            self.service.ingest("analyst", ingest_payload([fact(date="2026-03")], task_key="K"))
        self.assertEqual(caught.exception.category, "参数/口径校验拒绝")
        self.assertEqual(len(self.service.store.facts), 1)
        self.assertEqual(len(self.service.store.ingestion_tasks), 1)

    def test_same_key_different_measure_does_not_bypass_guard(self):
        self.service.ingest("analyst", ingest_payload([fact()], task_key="K"))
        with self.assertRaises(ServiceError) as caught:
            self.service.ingest("analyst", ingest_payload([fact(measure="wholesale")], task_key="K"))
        self.assertEqual(caught.exception.category, "参数/口径校验拒绝")
        self.assertIn("口径守卫", caught.exception.reason)
        self.assertEqual({f["measure_type"] for f in self.service.store.facts.values()}, {"retail"})

    def test_same_key_same_content_replays_terminal_task_with_report(self):
        first = self.service.ingest("analyst", ingest_payload([fact()], task_key="K"))
        second = self.service.ingest("analyst", ingest_payload([fact()], task_key="K"))
        self.assertTrue(second["idempotent"])
        self.assertEqual(second["task"]["status"], "succeeded")
        self.assertEqual(second["task"]["task_id"], first["task"]["task_id"])
        self.assertIsNotNone(second["quality_report"])
        self.assertEqual(len(self.service.store.ingestion_tasks), 1)

    def test_failed_gate_can_be_rerun_with_same_key_without_duplicate_facts(self):
        first = self.service.ingest("analyst", ingest_payload([fact(volume=-1)], task_key="K"))
        self.assertEqual(first["task"]["status"], "retrying")
        second = self.service.ingest("analyst", ingest_payload([fact()], task_key="K"))
        self.assertFalse(second["idempotent"])
        self.assertEqual(second["task"]["status"], "succeeded")
        self.assertEqual(second["task"]["task_id"], first["task"]["task_id"])
        self.assertEqual(second["task"]["retry_count"], 1)
        self.assertIn("retrying", second["task"]["sm03"])
        self.assertEqual(second["task"]["sm03"][-1], "succeeded")
        self.assertEqual(len(self.service.store.facts), 1)
        self.assertEqual(len(self.service.store.ingestion_tasks), 1)
        self.assertTrue(self.service.store.quality_reports[second["task"]["task_id"]]["gate_passed"])

    def test_gate_failure_does_not_write_accepted_facts(self):
        self.service.ingest("analyst", ingest_payload([fact(), fact(date="2026-02", volume=-1)]))
        self.assertEqual(self.service.store.facts, {})


class ScopeAndBackfillRegression(unittest.TestCase):
    """RM-02 逐记录隔离；RM-06 实际值类型 / 关联版本 / 冲突重放。"""

    def setUp(self):
        self.service = BackendService(config=config())

    def valid_payload(self, **overrides):
        snapshot = self.service.store.register_version("data", "analyst")
        payload = dict(fact(), version_id=snapshot["version_id"])
        payload.update(overrides)
        return payload

    def test_record_level_region_scope_is_enforced(self):
        service = BackendService(config=config("cn", ["ingest"], {"regions": ["CN"]}))
        with self.assertRaises(ServiceError) as caught:
            service.ingest("cn", ingest_payload([fact(region_code="EU")],
                                                region_code="CN", task_key="K"))
        self.assertEqual(caught.exception.category, "权限拒绝")
        self.assertEqual(service.store.facts, {})
        self.assertEqual(service.store.ingestion_tasks, {})

    def test_backfill_rejects_non_numeric_actual(self):
        with self.assertRaises(ServiceError) as caught:
            self.service.backfill("analyst", self.valid_payload(volume="not-a-number"))
        self.assertEqual(caught.exception.category, "参数/口径校验拒绝")
        self.assertEqual(self.service.store.backfills, {})

    def test_backfill_rejects_negative_actual(self):
        with self.assertRaises(ServiceError):
            self.service.backfill("analyst", self.valid_payload(volume=-5))
        self.assertEqual(self.service.store.backfills, {})

    def test_backfill_rejects_unknown_version(self):
        with self.assertRaises(ServiceError) as caught:
            self.service.backfill("analyst", dict(fact(), version_id="ver-does-not-exist"))
        self.assertEqual(caught.exception.category, "前置版本缺失")
        self.assertEqual(self.service.store.backfills, {})

    def test_conflicting_replay_is_reported_not_silently_ignored(self):
        payload = self.valid_payload()
        entry = self.service.backfill("analyst", payload)["backfill"]
        with self.assertRaises(ServiceError) as caught:
            self.service.backfill("analyst", dict(payload, volume=101))
        self.assertEqual(caught.exception.category, "参数/口径校验拒绝")
        self.assertIn("冲突", caught.exception.reason)
        key = (tuple(entry["grain_key"]), payload["version_id"])
        self.assertEqual(self.service.store.backfills[key]["actual"], 100)
        self.assertTrue(any(item["result"] == "conflict" for item in self.service.store.audit))

    def test_same_value_replay_keeps_idempotency(self):
        payload = self.valid_payload()
        self.service.backfill("analyst", payload)
        second = self.service.backfill("analyst", payload)
        self.assertTrue(second["idempotent"])
        self.assertEqual(len(self.service.store.backfills), 1)


if __name__ == "__main__":
    unittest.main()
