"""VBU-2/4 归一化、四要素、配置三元组与错误类别（AC-BA-03/05、AC-BG-03/04）。"""

import unittest

from contracts.errors import (
    ERROR_CATEGORIES,
    JUDGEMENT_DISABLED,
    PLACEHOLDER,
    BackendError,
    normalize_error,
)
from contracts.normalize import (
    MEASURE_TYPES,
    check_measure_consistency,
    normalize_config,
    normalize_interval,
    normalize_measure_type,
    normalize_result,
    normalize_task_state,
    normalize_version,
    require_four_elements,
    validate_measure,
)


class NormalizeTests(unittest.TestCase):
    def test_six_measures_and_cross_measure_rejection(self):
        self.assertEqual(len(MEASURE_TYPES), 6)
        self.assertEqual(set(MEASURE_TYPES), {"wholesale", "retail", "insurance", "delivery", "order", "export"})
        self.assertEqual(validate_measure(" Retail "), "retail")
        with self.assertRaises(BackendError) as ctx:
            validate_measure(None)
        self.assertEqual(ctx.exception.category, "validation-error")
        ok = check_measure_consistency([{"measure_type": "retail"}, {"measure_type": "retail"}])
        self.assertTrue(ok["ok"])
        conflict = check_measure_consistency([{"measure_type": "retail"}, {"measure_type": "wholesale"}])
        self.assertTrue(conflict["conflict"])
        unknown = check_measure_consistency([{"measure_type": "retail"}, {"measure_type": "?"}])
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["message"], "口径未配置")
        self.assertEqual(normalize_measure_type(None)["label"], "口径未配置")

    def test_four_elements_incomplete_never_padded(self):
        complete = {
            "measure_type": "retail",
            "point": 10,
            "interval": {"p10": 8, "p50": 10, "p90": 12},
            "assumptions": "机制夹具假设说明",
            "version": {"data_version": "d1", "feature_version": "f1", "model_version": "m1", "params_snapshot": {"h": "1m"}},
        }
        view = require_four_elements(complete)
        self.assertTrue(view.complete)
        self.assertEqual(set(view.four_elements), {"measure", "point", "interval", "assumptions", "version"})
        for key in ("point", "p10", "assumptions", "version"):
            broken = dict(complete)
            if key in ("point", "assumptions", "version"):
                broken[key] = None
            else:
                broken["interval"] = {"p50": 10, "p90": 12}
            partial = normalize_result(broken)
            self.assertFalse(partial.complete)
            self.assertTrue(partial.missing)
            with self.assertRaises(BackendError) as ctx:
                require_four_elements(broken)
            self.assertEqual(ctx.exception.category, "validation-error")
        self.assertFalse(normalize_interval({"p10": 8, "p50": 10}).present)

    def test_config_triple_unfilled_disables_judgement(self):
        unfilled = normalize_config({"value": None, "source": None, "status": "未回填"}, "deviation_alert_threshold")
        self.assertFalse(unfilled.judgement_enabled)
        self.assertIsNone(unfilled.value)
        self.assertEqual(unfilled.display, PLACEHOLDER)
        self.assertEqual(unfilled.as_dict()["judgement_note"], JUDGEMENT_DISABLED)
        filled = normalize_config({"value": 3, "source": "机制夹具标注来源", "status": "filled"}, "k")
        self.assertTrue(filled.judgement_enabled)
        self.assertEqual(filled.value, 3)

    def test_version_and_task_unknown(self):
        version = normalize_version({"data_version": "d", "feature_version": "f"})
        self.assertFalse(version.present)
        self.assertEqual(version.display, "版本未配置")
        self.assertTrue(normalize_version({"data_version": "d", "feature_version": "f", "model_version": "m", "params_snapshot": {}}).present)
        self.assertEqual(normalize_task_state("状态未识别"), "未知")

    def test_error_categories_are_distinguishable_and_never_swallowed(self):
        for category in ERROR_CATEGORIES:
            view = normalize_error(BackendError(category, "可区分原因"))
            self.assertEqual(view.category, category)
            self.assertEqual(view.detail, "可区分原因")
        self.assertEqual(normalize_error({"code": "quality_blocked"}).category, "quality-blocked")
        self.assertEqual(normalize_error({"code": "不存在的码"}).category, "unknown")
        self.assertTrue(normalize_error(BackendError("task-failed")).retryable)
        self.assertFalse(normalize_error(BackendError("permission-denied")).retryable)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
