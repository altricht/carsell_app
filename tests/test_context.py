"""结果上下文与六注入点的服务侧形状检查（BAC-21、design.md 3.3）。"""

import unittest

from carsell_app import context as ctx
from carsell_app.interfaces import INTERFACES


class ContextTests(unittest.TestCase):
    def test_empty_context_all_business_values_null(self):
        value = ctx.empty_context()
        for field in ("measure_type", "converted", "source_measure", "dictionary_version",
                      "version_ids", "horizon", "unit", "point", "p10", "p50", "p90",
                      "assumptions", "generated_at", "version_diff", "attribution",
                      "hierarchy_error", "hierarchy_levels"):
            self.assertIsNone(value[field], field)
        self.assertEqual(value["non_commitment"], ctx.NON_COMMITMENT)
        self.assertTrue(value["pending_fill"])
        self.assertTrue(value["pending_judgement"])
        self.assertEqual(value["series"], [])
        self.assertEqual(value["rows"], [])
        self.assertEqual(value["hierarchy_path"], [])

    def test_each_call_returns_independent_object(self):
        first = ctx.empty_context(["A"])
        second = ctx.empty_context()
        first["missing_items"].append("B")
        self.assertEqual(second["missing_items"], [])

    def test_compare_blocks_on_missing_fields(self):
        result = ctx.compare_contexts(ctx.empty_context(), ctx.empty_context())
        self.assertTrue(result["blocked"])
        self.assertFalse(result["consistent"])
        self.assertEqual(result["mismatched_fields"], list(ctx.COMPARE_FIELDS))
        self.assertIn("阻断", result["reason"])

    def test_compare_consistent_only_when_all_fields_present_and_equal(self):
        page = {field: "fixture" for field in ctx.COMPARE_FIELDS}
        export = dict(page)
        self.assertTrue(ctx.compare_contexts(page, export)["consistent"])
        export["unit"] = "other"
        result = ctx.compare_contexts(page, export)
        self.assertTrue(result["blocked"])
        self.assertEqual(result["mismatched_fields"], ["unit"])

    def test_action_manifest_unavailable(self):
        manifest = ctx.action_manifest()
        self.assertEqual(tuple(manifest), ctx.ACTION_NAMES)
        for item in manifest.values():
            self.assertFalse(item["available"])
            self.assertEqual(item["reason"], "动作未接入")

    def test_injections_cover_six_points(self):
        points = ctx.injections(ctx.empty_context(), {"capabilities": [], "denyReason": ""})
        self.assertEqual(set(points), {
            "__CARSELL_RESULT_CONTEXT__", "__CARSELL_PERMISSIONS__", "__CARSELL_TASK__",
            "__CARSELL_VERSION__", "__CARSELL_EXPORT_CONTEXT__", "__CARSELL_ACTIONS__",
        })
        self.assertIsNone(points["__CARSELL_EXPORT_CONTEXT__"])
        self.assertEqual(points["__CARSELL_TASK__"]["trajectory"], [])

    def test_interface_manifest_is_seven_existing_read_only_categories(self):
        self.assertEqual([item["id"] for item in INTERFACES],
                         [f"BAPI-0{i}" for i in range(1, 8)])
        self.assertFalse(any(item["write_to_downstream"] for item in INTERFACES))
        self.assertEqual(INTERFACES[0]["direction"], "入")


if __name__ == "__main__":
    unittest.main()
