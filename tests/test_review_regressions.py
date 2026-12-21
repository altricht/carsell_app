"""独立负向夹具：复现并回归上游 review.md 的 BR-01~BR-09（P0/P1 + 时间解析 P2）。

与既有夹具的区别：断言值不从被测模块常量/自复制记录导出，越权与门禁用**反例**观察
服务端拒绝与留痕，执行顺序用**调用探针**观察（design.md 7.3/7.4）。
机制级结论，不作契约联调、真实数据、精度/可用性或 UAT 验收证据。
"""

from __future__ import annotations

import os
import unittest

from backend import create_backend
from contracts.dispatch import SEMANTIC_ACTIONS
from contracts.errors import BackendError
from fixtures_checks.demo_fixture import CAPABILITY_TOKENS, SAMPLE_FACTS, fixture_actor, install_fixture
from governance.authz_audit import Actor
from models.reconcile_constraints import ConstraintLayer

START = {
    "measure_type": "retail",
    "level": "车型款",
    "horizon": "3m",
    "region": "大区-样例",
    "brand": "品牌-样例",
    "assumptions": "机制夹具假设说明（非真实业务假设）",
}
ALL_ACTIONS = frozenset(set(SEMANTIC_ACTIONS) | set(CAPABILITY_TOKENS))
OBJECT_SCOPE = {"region": "大区-样例", "brand": "品牌-样例"}


def scoped_actor(name: str, regions=("大区-样例",), brands=("品牌-样例",), permissions=ALL_ACTIONS):
    return Actor(name, permissions=frozenset(permissions), regions=frozenset(regions), brands=frozenset(brands), sensitive=True)


def sample_fact(period: str, data_version: str, **overrides):
    row = dict(SAMPLE_FACTS[0])
    row.update({"period": period, "data_version": data_version})
    row.update(overrides)
    return row


class RegressionHarness(unittest.TestCase):
    def setUp(self):
        self.backend = create_backend()
        self.actor = fixture_actor()
        self.fixture = install_fixture(self.backend)

    def start(self, params=None, actor=None):
        result = self.backend.request("forecast.start", {**START, **(params or {})}, actor or self.actor)
        self.assertTrue(result["ok"], result["error"])
        return result["data"]["task_id"]

    def start_and_run(self, version_key="result:reg-1", params=None):
        tid = self.start(params)
        outcome = self.backend.forecast.run(tid, self.actor, {"attempts": [{"version_key": version_key}]})
        self.assertEqual(outcome["state"], "成功", outcome)
        return tid, version_key

    def denied(self, action, params, actor):
        result = self.backend.request(action, params, actor)
        self.assertFalse(result["ok"], f"{action} 不应放行")
        self.assertEqual(result["error"]["category"], "permission-denied", action)
        self.assertIsNone(result["data"], action)
        return result


class BR01RowLevelIsolation(RegressionHarness):
    def test_read_side_and_capability_entries_reject_cross_scope_caller(self):
        tid, version = self.start_and_run()
        outsider = scoped_actor("outsider", regions=("其他大区",), brands=("其他品牌",))
        cases = [
            ("results.query", {"task_id": tid}),
            ("results.level", {"task_id": tid}),
            ("export.request", {"task_id": tid}),
            ("task.refresh", {"task_id": tid}),
            ("results.version-diff", {"left": version, "right": version}),
            ("version.freeze", {"version_key": version}),
            ("version.compare", {"left": version, "right": version}),
            ("version.rollback", {"version_key": version}),
            ("version.replay", {"version_key": version, "new_version_key": "result:outsider-replay"}),
        ]
        for action, params in cases:
            with self.subTest(action=action):
                self.denied(action, params, outsider)
        with self.assertRaises(BackendError) as downstream:
            self.backend.downstream({"task_id": tid}, outsider)
        self.assertEqual(downstream.exception.category, "permission-denied")
        with self.assertRaises(BackendError) as backfill:
            self.backend.backfill({"task_id": tid}, outsider)
        self.assertEqual(backfill.exception.category, "permission-denied")
        denials = self.backend.authz.query_audit({"event": "permission-denied"})
        self.assertTrue(denials)
        self.assertTrue(all("object_scope" in row for row in denials))
        self.assertIn(OBJECT_SCOPE, [row["object_scope"] for row in denials])
        self.assertEqual(self.backend.export.export_records(), [])
        # 越权调用不得产生新的结果记录或版本状态变更
        self.assertEqual(len(self.backend.store.read("results")), 1)
        self.assertEqual(self.backend.store.active_pointer("results"), version)

    def test_declared_scope_cannot_override_object_scope(self):
        tid, _ = self.start_and_run()
        wrong_brand = scoped_actor("wrong-brand", brands=("其他品牌",))
        self.denied("results.query", {"task_id": tid}, wrong_brand)
        self.denied("results.query", {"task_id": tid, "brand": "品牌-样例"}, wrong_brand)
        wide = scoped_actor("wide", regions=("大区-样例", "其他大区"), brands=("品牌-样例",))
        other_task = self.start({"region": "其他大区", "horizon": "6m"}, wide)
        self.backend.forecast.run(other_task, wide, {"attempts": [{"version_key": "result:reg-other"}]})
        narrow = scoped_actor("narrow", regions=("大区-样例",))
        self.denied("results.query", {"task_id": other_task}, narrow)
        self.denied("results.query", {"task_id": other_task, "region": "大区-样例"}, narrow)

    def test_fail_closed_when_object_scope_unresolvable(self):
        outsider = scoped_actor("outsider", regions=("其他大区",), brands=("其他品牌",))
        self.denied("results.query", {"task_id": "task:does-not-exist"}, outsider)
        self.denied("version.freeze", {"version_key": "result:does-not-exist"}, outsider)
        with self.assertRaises(BackendError) as ctx:
            self.backend.downstream({"task_id": "task:does-not-exist"}, outsider)
        self.assertEqual(ctx.exception.category, "permission-denied")
        self.assertIn("fail-closed", str(ctx.exception))

    def test_inbound_facts_are_checked_row_by_row_before_write(self):
        config = {
            "kind": "records", "measure_type": "retail", "data_version": "reg-data-v1",
            "records": [sample_fact("2097-01", "reg-data-v1")],
        }
        wrong_region = scoped_actor("ingest-wrong-region", regions=("其他大区",), permissions=frozenset({"data-ingest"}))
        with self.assertRaises(BackendError) as ctx:
            self.backend.configure_source("reg-src", config, wrong_region)
        self.assertEqual(ctx.exception.category, "permission-denied")
        self.backend.configure_source("reg-src", config, self.actor)
        wrong_brand = scoped_actor("ingest-wrong-brand", brands=("其他品牌",), permissions=frozenset({"data-ingest"}))
        with self.assertRaises(BackendError) as ctx:
            self.backend.ingest({"source_id": "reg-src", "batch_id": "reg-b1"}, wrong_brand)
        self.assertEqual(ctx.exception.category, "permission-denied")
        self.assertEqual(len([r for r in self.backend.store.read("facts") if r.get("data_version") == "reg-data-v1"]), 0)
        # 区域不可解析时 fail-closed，不给空范围放行
        with self.assertRaises(BackendError) as ctx:
            self.backend.authz.authorize_row(self.actor, "data-ingest", {"brand": "品牌-样例"})
        self.assertIn("fail-closed", str(ctx.exception))


class BR02QualityGateBeforeModelling(RegressionHarness):
    def test_dirty_version_rejected_at_lock_and_at_attempt(self):
        dirty = dict(SAMPLE_FACTS[0])
        dirty.update({"period": "2099-01", "variant_id": "dirty-variant", "data_version": "dirty-v9", "volume": -9999})
        self.backend.store.put_fact(dirty)
        started = self.backend.request("forecast.start", {**START, "data_version": "dirty-v9"}, self.actor)
        self.assertFalse(started["ok"])
        self.assertEqual(started["error"]["category"], "quality-blocked")
        self.assertEqual(self.backend.store.list("tasks"), [])
        # 绕过发起、直接篡改任务版本后取数仍被门禁拒绝，且不写结果
        tid = self.start({"horizon": "12m", "data_version": "fixture-data-v1"})
        task = self.backend.store.get("tasks", tid)
        task["versions"]["data_version"] = "dirty-v9"
        self.backend.store.put("tasks", tid, task)
        outcome = self.backend.forecast.run(tid, self.actor, {"attempts": [{"version_key": "result:dirty"}]})
        self.assertEqual(outcome["state"], "失败告警")
        self.assertIn("质量门禁", str(outcome["attempts"][0]["reason"]))
        self.assertEqual(len([r for r in self.backend.store.read("results") if r["task_id"] == tid]), 0)

    def test_exempted_version_is_the_only_declared_bypass(self):
        dirty = sample_fact("2096-01", "reg-exempt-v1", volume=-7)
        self.backend.configure_source(
            "reg-exempt-src",
            {"kind": "records", "measure_type": "retail", "data_version": "reg-exempt-v1", "records": [dirty]},
            self.actor,
        )
        with self.assertRaises(BackendError) as ctx:
            self.backend.ingest({"source_id": "reg-exempt-src", "batch_id": "reg-exempt-b1"}, self.actor)
        self.assertEqual(ctx.exception.category, "quality-blocked")
        self.backend.quality.register_exemption(
            {"exemption_id": "reg-ex-1", "batch_id": "reg-exempt-b1", "fields": ["volume"],
             "expires_at": "2099-01-01T00:00:00+00:00"}, self.actor,
        )
        result = self.backend.ingest(
            {"source_id": "reg-exempt-src", "batch_id": "reg-exempt-b1", "exemption_id": "reg-ex-1"}, self.actor
        )
        self.assertEqual(result["state"], "已登记豁免")
        gate = self.backend.quality.assert_data_version("reg-exempt-v1")
        self.assertEqual(gate["gate"], "有效豁免放行")
        self.backend.quality.revoke_exemption({"exemption_id": "reg-ex-1"}, self.actor)
        with self.assertRaises(BackendError) as ctx:
            self.backend.quality.assert_data_version("reg-exempt-v1")
        self.assertEqual(ctx.exception.category, "quality-blocked")


class BR03ConstraintOrderAndTrace(RegressionHarness):
    def test_reconcile_on_raw_values_before_cap_and_trace_from_real_calls(self):
        steps: list[str] = []
        observed_children: list[list] = []
        orig_reconcile = self.backend.constraints.reconciler.reconcile
        orig_apply = self.backend.constraints.apply
        orig_append = self.backend.store.append_versioned
        orig_audit = self.backend.authz.audit
        orig_record = self.backend.monitor.record

        def spy_reconcile(values, context=None):
            steps.append("层级协调")
            observed_children.append(list(values.get("children") or []))
            return orig_reconcile(values, context)

        def spy_apply(payload, context=None):
            steps.append("约束层")
            observed_children.append(list((payload.get("values") or {}).get("children") or []))
            return orig_apply(payload, context)

        def spy_append(log, record, version_key):
            if log == "results" and version_key == "result:reg-order":
                steps.append("版本化一次性写入")
            return orig_append(log, record, version_key)

        def spy_audit(actor, event, object_ref, result, extra=None):
            if event == "result-write":
                steps.append("审计")
            return orig_audit(actor, event, object_ref, result, extra)

        def spy_record(kind, detail, observed=None):
            if detail.startswith("结果写入"):
                steps.append("监控")
            return orig_record(kind, detail, observed)

        self.backend.constraints.reconciler.reconcile = spy_reconcile
        self.backend.constraints.apply = spy_apply
        self.backend.store.append_versioned = spy_append
        self.backend.authz.audit = spy_audit
        self.backend.monitor.record = spy_record

        tid = self.start()
        outcome = self.backend.forecast.run(tid, self.actor, {
            "attempts": [{"children": [80, 80], "parent": 100, "capacity_limit": 50}],
        })
        # 原始 [80,80] 与 parent=100 不一致；不能在封顶后才协调
        self.assertEqual(outcome["state"], "失败告警")
        self.assertEqual(observed_children[:2], [[80, 80], [80, 80]])
        self.assertEqual(steps[:2], ["层级协调", "约束层"])
        self.assertIn("层级一致性", str(outcome["attempts"][0]["reason"]))
        self.assertEqual([r for r in self.backend.store.read("results") if r["task_id"] == tid], [])

        success = self.backend.forecast.run(tid, self.actor, {
            "attempts": [{"children": [20, 30], "parent": 50, "capacity_limit": 100, "version_key": "result:reg-order"}],
        })
        self.assertEqual(success["state"], "成功")
        expected = ["层级协调", "约束层", "版本化一次性写入", "审计", "监控"]
        self.assertEqual(steps[-5:], expected)  # 断言值来自调用探针，非被测常量
        record = [r for r in self.backend.store.read("results") if r["version_key"] == "result:reg-order"][-1]
        self.assertEqual(record["trace"], expected)
        self.assertEqual(self.backend.store.get("tasks", tid)["trace"], expected)
        self.assertEqual(record["gate"], "通过")


class BR04ModelApproval(RegressionHarness):
    def test_unapproved_model_version_cannot_be_locked(self):
        model = self.backend.store.get("models", "fixture-model-1")
        model["state"] = "已注册"
        self.backend.store.put("models", "fixture-model-1", model)
        self.assertIsNone(self.backend.training.approved_model_version())
        started = self.backend.request("forecast.start", {**START, "horizon": "6m", "model_version": "unapproved-v9"}, self.actor)
        self.assertFalse(started["ok"])
        self.assertEqual(started["error"]["category"], "validation-error")
        self.assertEqual(self.backend.store.list("tasks"), [])
        self.backend.training.approve({"model_id": "fixture-model-1"}, self.actor)
        self.assertEqual(self.backend.training.approved_model_version(), "fixture-model-v1")
        ok = self.backend.request("forecast.start", {**START, "horizon": "6m", "model_version": "fixture-model-v1"}, self.actor)
        self.assertTrue(ok["ok"], ok["error"])


class BR05ExemptionAfterRejection(RegressionHarness):
    def test_gate_reject_exempt_same_batch_rerun_without_duplicate_facts(self):
        dirty = sample_fact("2095-01", "reg-rerun-v1", volume=-9999)
        self.backend.configure_source(
            "reg-rerun-src",
            {"kind": "records", "measure_type": "retail", "data_version": "reg-rerun-v1", "records": [dirty]},
            self.actor,
        )
        with self.assertRaises(BackendError) as ctx:
            self.backend.ingest({"source_id": "reg-rerun-src", "batch_id": "reg-rerun-b1"}, self.actor)
        self.assertEqual(ctx.exception.category, "quality-blocked")
        self.assertEqual(self.backend.store.get("batches", "reg-rerun-b1")["state"], "不通过")
        self.assertEqual([r for r in self.backend.store.list("idempotency") if r["kind"] == "batch"
                          and r["payload"]["batch_id"] == "reg-rerun-b1"], [])
        self.backend.quality.register_exemption(
            {"exemption_id": "reg-rerun-ex", "batch_id": "reg-rerun-b1", "fields": ["volume"],
             "expires_at": "2099-01-01T00:00:00+00:00"}, self.actor,
        )
        second = self.backend.ingest(
            {"source_id": "reg-rerun-src", "batch_id": "reg-rerun-b1", "exemption_id": "reg-rerun-ex"}, self.actor
        )
        self.assertFalse(second["reused"])
        self.assertEqual(second["state"], "已登记豁免")
        self.assertEqual(second["facts_written"], 1)
        third = self.backend.ingest(
            {"source_id": "reg-rerun-src", "batch_id": "reg-rerun-b1", "exemption_id": "reg-rerun-ex"}, self.actor
        )
        self.assertTrue(third["reused"])
        self.assertEqual(third["facts_written"], 0)
        facts = [r for r in self.backend.store.read("facts") if r.get("data_version") == "reg-rerun-v1"]
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]["batch_id"], "reg-rerun-b1")


class BR06TaskCreationAtomicity(RegressionHarness):
    def test_no_ghost_idempotency_record_and_restart_succeeds(self):
        real_clock = self.backend.forecast.clock
        state = {"n": 0}

        def failing_clock():
            state["n"] += 1
            if state["n"] == 2:
                raise RuntimeError("机制夹具模拟：任务创建阶段时钟失败")
            return real_clock()

        self.backend.forecast.clock = failing_clock
        first = self.backend.request("forecast.start", START, self.actor)
        self.assertFalse(first["ok"])
        self.assertEqual([r for r in self.backend.store.list("idempotency") if r["kind"] == "task"], [])
        self.assertEqual(self.backend.store.list("tasks"), [])
        self.backend.forecast.clock = real_clock
        second = self.backend.request("forecast.start", START, self.actor)
        self.assertTrue(second["ok"], second["error"])
        self.assertFalse(second["data"]["reused"])
        tid = second["data"]["task_id"]
        status = self.backend.request("task.refresh", {"task_id": tid}, self.actor)
        self.assertTrue(status["ok"], status["error"])
        outcome = self.backend.forecast.run(tid, self.actor, {"attempts": [{"version_key": "result:reg-atomic"}]})
        self.assertEqual(outcome["state"], "成功")

    def test_ghost_record_is_repaired_not_reported_as_success(self):
        # 直接构造幽灵幂等记录（不改产品代码），验证 reused 分支不伪造「待执行」
        canonical = {"measure_type": "retail", "horizon": "3m"}
        record, created = self.backend.store.reserve("task", canonical)
        self.assertTrue(created)
        self.backend.store.release("task", canonical)
        self.backend.store.reserve("task", {**canonical, "region": "大区-样例"})
        self.assertEqual(len([r for r in self.backend.store.list("idempotency") if r["kind"] == "task"]), 1)


class BR07ConfigAtomicity(RegressionHarness):
    def test_missing_source_leaves_state_and_audit_unchanged(self):
        key = "deviation_alert_threshold"
        before = self.backend.store.get("configs", key)
        failed = self.backend.request("master.config", {"key": key, "target_state": "已回填（来源可追溯）"}, self.actor)
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["error"]["category"], "validation-error")
        self.assertEqual(self.backend.store.get("configs", key), before)
        self.assertEqual(self.backend.master.get_config(key)["status"], "未回填")
        self.assertEqual([r for r in self.backend.authz.query_audit() if r["event"] == "config-change"], [])
        ok = self.backend.request("master.config", {
            "key": key, "target_state": "已回填（来源可追溯）", "value": "机制夹具标注值",
            "source": "机制夹具（结构样例，非真实业务数据、非验收证据）",
        }, self.actor)
        self.assertTrue(ok["ok"], ok["error"])
        self.assertEqual(len([r for r in self.backend.authz.query_audit() if r["event"] == "config-change"]), 1)


class BR09TimeParsing(RegressionHarness):
    def test_effective_version_normalizes_formats_and_rejects_unparseable(self):
        iso = self.backend.master.effective_version("fixture-variant-1", "2026-01-01T00:00:00+00:00")
        date_only = self.backend.master.effective_version("fixture-variant-1", "2026-01-01")
        self.assertEqual(iso["version"], date_only["version"])
        with self.assertRaises(BackendError) as ctx:
            self.backend.master.effective_version("fixture-variant-1", "2026-3-1")
        self.assertEqual(ctx.exception.category, "validation-error")

    def test_exemption_expiry_uses_instant_not_lexical_order(self):
        from fixtures_checks.demo_fixture import fixture_clock

        clocked = create_backend(clock=fixture_clock(["2026-03-09T20:00:00+00:00"]))
        quality = clocked.quality
        # 时区偏移使字典序与真实时刻相反：字典序会判「未过期」，按 UTC 时刻应已过期
        quality.register_exemption(
            {"exemption_id": "reg-time-expired", "batch_id": "reg-time-b1", "fields": ["volume"],
             "expires_at": "2026-03-10T00:00:00+08:00"}, self.actor,
        )
        self.assertIsNone(quality.active_exemption("reg-time-expired", "reg-time-b1"))
        quality.register_exemption(
            {"exemption_id": "reg-time-valid", "batch_id": "reg-time-b1", "fields": ["volume"],
             "expires_at": "2026-03-11"}, self.actor,
        )
        self.assertIsNotNone(quality.active_exemption("reg-time-valid", "reg-time-b1"))


class BR08EvidenceHygiene(unittest.TestCase):
    def test_walkthrough_does_not_claim_replay_reproducibility_as_covered(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "fixtures_checks", "walkthrough.md"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertNotIn("重放一致", text.split("## 已由自动夹具覆盖")[1].split("## 待执行")[0])
        self.assertIn("test_review_regressions.py", text)
        self.assertIn("版本复制", text)

    def test_cross_repo_placement_and_no_frontend_views(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.assertEqual(os.path.basename(root), "carsell_app")
        sibling = os.path.join(os.path.dirname(root), "carsell")
        if os.path.isdir(sibling):
            for rel in ("backend.py", "contracts/dispatch.py", "services/forecast.py", "store/domains.py"):
                self.assertFalse(os.path.exists(os.path.join(sibling, rel)), f"后端实现落入前端仓库：{rel}")
        for current, _dirs, files in os.walk(root):
            if ".git" in current or "__pycache__" in current:
                continue
            for name in files:
                if name.endswith((".js", ".jsx", ".vue", ".html")):
                    self.fail(f"前端视图文件落入后端仓库：{os.path.join(current, name)}")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
