"""BD-S5 / BD-VP-04 · 12 个月预测产出、三态语义、留痕与无泄漏检查。

只对结构、月份、值域和由历史可导出的点做判定；不含精度阈值或「优于基线」断言。
"""

import copy
import json
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from carsell_app.baseline import seasonal_naive  # noqa: E402
from carsell_app.contract import (  # noqa: E402
    history_series,
    is_month,
    month_at,
    month_index,
    validate_contract,
    validate_forecast_entry,
)
from carsell_app.forecast import (  # noqa: E402
    HORIZON,
    METHOD_VERSION,
    MIN_HISTORY,
    PERIOD,
    build_forecast_entries,
    build_forecast_entry,
    build_trace,
    forecast_status,
)

DATA_FILE = ROOT / "data" / "carsell.sample.json"
TRACE_KEYS = ("data_version", "method_version", "parameters_snapshot", "measure_type", "generated_at")


def load_data():
    with DATA_FILE.open(encoding="utf-8") as fp:
        return json.load(fp)


class ForecastStatusTests(unittest.TestCase):
    def setUp(self):
        self.d = load_data()
        self.ok_model = "sample-a1"
        self.short_model = "sample-b3"
        self.gap_model = "sample-d3"

    def test_success_shape_matches_if03(self):
        res = forecast_status(self.d, self.ok_model)
        self.assertEqual(res["status"], "success")
        self.assertEqual(len(res["points"]), HORIZON)
        self.assertNotIn("reason", res)
        for key in TRACE_KEYS:
            self.assertTrue(res["trace"][key])
        self.assertEqual(res["trace"]["measure_type"], self.d["meta"]["measure_type"])
        ok, message = validate_forecast_entry(self.d, self.ok_model, {"measure_type": self.d["meta"]["measure_type"], "points": res["points"]})
        self.assertTrue(ok, message)

    def test_success_points_are_consecutive_and_non_negative(self):
        points = forecast_status(self.d, self.ok_model)["points"]
        hist = history_series(self.d, self.ok_model)
        self.assertEqual(points[0]["month"], month_at(month_index(hist[-1]["month"]) + 1))
        for i, point in enumerate(points):
            self.assertTrue(is_month(point["month"]))
            self.assertTrue(math.isfinite(point["value"]) and point["value"] >= 0)
            if i:
                self.assertEqual(point["month"], month_at(month_index(points[i - 1]["month"]) + 1))

    def test_insufficient_states_have_no_points_and_have_reason(self):
        for model_id in (self.short_model, self.gap_model):
            res = forecast_status(self.d, model_id)
            self.assertEqual(res["status"], "insufficient")
            self.assertNotIn("points", res)
            self.assertNotIn("trace", res)
            self.assertTrue(res["reason"])
        removed = copy.deepcopy(self.d)
        removed["forecasts"].pop(self.ok_model)
        res = forecast_status(removed, self.ok_model)
        self.assertEqual(res["status"], "insufficient")
        self.assertNotIn("points", res)

    def test_error_states_have_no_points_and_have_reason(self):
        res = forecast_status(self.d, "unknown-model")
        self.assertEqual(res["status"], "error")
        self.assertNotIn("points", res)
        self.assertTrue(res["reason"])
        broken = copy.deepcopy(self.d)
        broken["forecasts"][self.ok_model]["points"] = broken["forecasts"][self.ok_model]["points"][:11]
        res = forecast_status(broken, self.ok_model)
        self.assertEqual(res["status"], "error")
        self.assertNotIn("points", res)
        self.assertTrue(res["reason"])
        broken = copy.deepcopy(self.d)
        broken["meta"]["measure_type"] = "unknown-measure"
        res = forecast_status(broken, self.ok_model)
        self.assertEqual(res["status"], "error")
        self.assertNotIn("points", res)

    def test_single_model_only(self):
        # 非字符串/多值车型标识走可读的 error 态，而非多选/批量消费。
        res = forecast_status(self.d, ["sample-a1", "sample-a2"])
        self.assertEqual(res["status"], "error")
        self.assertNotIn("points", res)
        self.assertTrue(res["reason"])

    def test_status_does_not_mutate_contract(self):
        snapshot = copy.deepcopy(self.d)
        forecast_status(self.d, self.ok_model)
        self.assertEqual(self.d, snapshot)


class ForecastProductionTests(unittest.TestCase):
    def setUp(self):
        self.d = load_data()

    def test_build_forecast_entry_uses_only_history_slice(self):
        for model_id in list(self.d["forecasts"])[:3]:
            entry = build_forecast_entry(self.d, model_id)
            self.assertIsNotNone(entry)
            self.assertEqual(entry["measure_type"], self.d["meta"]["measure_type"])
            hist = history_series(self.d, model_id)
            values = [p["value"] for p in hist]
            growing = list(values)
            expected = []
            for _ in range(HORIZON):
                value = seasonal_naive(growing, period=PERIOD)
                expected.append(value)
                growing.append(value)
            self.assertEqual([p["value"] for p in entry["points"]], expected)
            # 12 点等价于最后 12 个月历史值按月重复，无未来信息参与。
            self.assertEqual([p["value"] for p in entry["points"]], values[-MIN_HISTORY:])

    def test_build_forecast_entry_start_month_and_measure(self):
        entry = build_forecast_entry(self.d, "sample-a1")
        hist = history_series(self.d, "sample-a1")
        self.assertEqual(entry["points"][0]["month"], month_at(month_index(hist[-1]["month"]) + 1))
        self.assertEqual(validate_forecast_entry(self.d, "sample-a1", entry), (True, ""))

    def test_ineligible_models_return_none(self):
        self.assertIsNone(build_forecast_entry(self.d, "sample-b3"))
        self.assertIsNone(build_forecast_entry(self.d, "sample-d3"))
        self.assertIsNone(build_forecast_entry(self.d, "unknown-model"))

    def test_batch_skips_ineligible_and_output_validates(self):
        entries = build_forecast_entries(self.d, [m["model_id"] for m in self.d["models"]])
        self.assertEqual(len(entries), 10)
        self.assertNotIn("sample-b3", entries)
        self.assertNotIn("sample-d3", entries)
        out = copy.deepcopy(self.d)
        out["forecasts"] = entries
        validate_contract(out)

    def test_build_trace_comes_from_actual_arguments(self):
        trace = build_trace(self.d, METHOD_VERSION, '{"method":"seasonal_naive"}', "2026-12-30")
        self.assertEqual(tuple(sorted(trace)), tuple(sorted(TRACE_KEYS)))
        self.assertEqual(trace["data_version"], self.d["meta"]["data_version"])
        self.assertEqual(trace["measure_type"], self.d["meta"]["measure_type"])
        self.assertEqual(trace["method_version"], METHOD_VERSION)
        self.assertEqual(trace["generated_at"], "2026-12-30")
        with self.assertRaises(ValueError):
            build_trace(self.d, "", '{"method":"seasonal_naive"}', "2026-12-30")

    def test_no_numeric_precision_claims_in_forecast_paths(self):
        # 只检查「带数值的精度/优于基线结论」；声明不承诺精度的说明文字不算结论。
        import re
        pattern = re.compile(r"优于基线\s*\d|精度[^\n]{0,8}阈值\s*[:=]\s*\d|阈值\s*[:=]\s*\d")
        for path in (ROOT / "src" / "carsell_app" / "contract.py", ROOT / "src" / "carsell_app" / "forecast.py", ROOT / "tools" / "build_contract.py"):
            self.assertIsNone(pattern.search(path.read_text(encoding="utf-8")), path.name)


if __name__ == "__main__":
    unittest.main()
