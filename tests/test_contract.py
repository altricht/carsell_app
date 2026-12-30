"""BD-S3 / BD-VP-03 · IF-01 契约全量校验与只读派生的正负用例。

纯 unittest + 标准库，并入 `python3 -m unittest discover -s tests -v`。
样例契约中的计数/数值均为只读观察到的演示数据，不是真实市场统计。
"""

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from carsell_app.contract import (  # noqa: E402
    CATEGORIES,
    TOP_LEVEL_KEYS,
    ContractError,
    derive_candidates,
    history_series,
    load_contract,
    month_at,
    month_index,
    next_month,
    validate_contract,
    validate_forecast_entry,
)
from carsell_app.measures import (  # noqa: E402
    MEASURE_TYPES,
    assert_same_measure,
    sum_volume,
    validate_measure,
)

DATA_FILE = ROOT / "data" / "carsell.sample.json"


def load_data():
    with DATA_FILE.open(encoding="utf-8") as fp:
        return json.load(fp)


def first_model(d):
    return d["models"][0]["model_id"]


class ContractValidationTests(unittest.TestCase):
    def setUp(self):
        self.d = load_data()

    def test_load_contract_and_valid_contract_passes(self):
        d = load_contract(DATA_FILE)
        self.assertIs(validate_contract(d), d)
        self.assertEqual(tuple(sorted(d.keys())), tuple(sorted(TOP_LEVEL_KEYS)))
        self.assertEqual(tuple(d["categories"]), CATEGORIES)
        self.assertIn(d["meta"]["measure_type"], MEASURE_TYPES)
        self.assertEqual(validate_measure(d["meta"]["measure_type"]), d["meta"]["measure_type"])

    def test_check_meta_and_sample_annotation(self):
        for key in ("data_version", "generated_at", "source_kind", "source_note"):
            bad = copy.deepcopy(self.d)
            bad["meta"][key] = ""
            with self.assertRaises(ContractError):
                validate_contract(bad)
        bad = copy.deepcopy(self.d)
        bad["meta"]["measure_type"] = "unknown-measure"
        with self.assertRaises(ContractError):
            validate_contract(bad)
        bad = copy.deepcopy(self.d)
        bad["meta"]["source_note"] = "未标注来源"
        with self.assertRaises(ContractError):
            validate_contract(bad)
        bad = copy.deepcopy(self.d)
        bad["meta"]["data_version"] = "real-2026-12-30"
        with self.assertRaises(ContractError):
            validate_contract(bad)

    def test_missing_top_level_keys_rejected(self):
        for key in TOP_LEVEL_KEYS:
            bad = copy.deepcopy(self.d)
            del bad[key]
            with self.assertRaises(ContractError):
                validate_contract(bad)

    def test_categories_enum_positive_and_negative(self):
        bad = copy.deepcopy(self.d)
        bad["categories"] = list(CATEGORIES[:-1]) + ["跑车"]
        with self.assertRaises(ContractError):
            validate_contract(bad)
        bad = copy.deepcopy(self.d)
        bad["categories"] = list(CATEGORIES) + ["房车"]
        with self.assertRaises(ContractError):
            validate_contract(bad)
        bad = copy.deepcopy(self.d)
        bad["models"][0]["category"] = "跑车"
        with self.assertRaises(ContractError):
            validate_contract(bad)

    def test_master_data_uniqueness_and_maker_binding(self):
        for mutate in (
            lambda d: d["models"][1].update(model_id=d["models"][0]["model_id"]),
            lambda d: d["makers"][1].update(name=d["makers"][0]["name"]),
            lambda d: d["models"][0].update(maker="清单外厂商"),
            lambda d: d["models"][0].update(name=""),
        ):
            bad = copy.deepcopy(self.d)
            mutate(bad)
            with self.assertRaises(ContractError):
                validate_contract(bad)

    def test_sales_facts_rules(self):
        bad = copy.deepcopy(self.d)
        bad["sales"][0]["measure_type"] = "wholesale"
        with self.assertRaises(ContractError):
            validate_contract(bad)
        bad = copy.deepcopy(self.d)
        bad["sales"][0]["volume"] = -1
        with self.assertRaises(ContractError):
            validate_contract(bad)
        bad = copy.deepcopy(self.d)
        bad["sales"][0]["month"] = "2025-13"
        with self.assertRaises(ContractError):
            validate_contract(bad)
        bad = copy.deepcopy(self.d)
        bad["sales"][1]["month"] = bad["sales"][0]["month"]
        bad["sales"][1]["model_id"] = bad["sales"][0]["model_id"]
        with self.assertRaises(ContractError):
            validate_contract(bad)
        bad = copy.deepcopy(self.d)
        bad["sales"][0]["model_id"] = "unknown-model"
        with self.assertRaises(ContractError):
            validate_contract(bad)
        bad = copy.deepcopy(self.d)
        bad["sales"][0]["volume"] = float("nan")
        with self.assertRaises(ContractError):
            validate_contract(bad)

    def test_missing_month_is_explicit_none_not_zero(self):
        hist = history_series(self.d, first_model(self.d))
        self.assertTrue(hist)
        self.assertEqual(len({p["month"] for p in hist}), len(hist))
        gapped = copy.deepcopy(self.d)
        mid = hist[len(hist) // 2]["month"]
        gapped["sales"] = [f for f in gapped["sales"] if not (f["model_id"] == first_model(self.d) and f["month"] == mid)]
        gapped_hist = history_series(gapped, first_model(gapped))
        self.assertIn({"month": mid, "value": None}, gapped_hist)
        self.assertNotIn({"month": mid, "value": 0}, gapped_hist)
        # 缺失月份在契约中缺席而非以 0 填充；校验器不改写该事实集合。
        self.assertFalse(any(f["month"] == mid and f["model_id"] == first_model(self.d) for f in gapped["sales"]))

    def test_month_helpers(self):
        self.assertEqual(month_index("2025-01"), 2025 * 12)
        self.assertEqual(month_at(month_index("2025-12")), "2025-12")
        self.assertEqual(next_month("2025-12"), "2026-01")

    def test_forecast_entry_rules(self):
        mid = first_model(self.d)
        entry = self.d["forecasts"][mid]
        self.assertEqual(validate_forecast_entry(self.d, mid, entry), (True, ""))
        bad_entry = copy.deepcopy(entry)
        bad_entry["points"] = bad_entry["points"][:11]
        self.assertFalse(validate_forecast_entry(self.d, mid, bad_entry)[0])
        self.assertEqual(validate_forecast_entry(self.d, mid, None)[0], False)
        cases = []
        e = copy.deepcopy(entry)
        e["points"] = e["points"] + [dict(e["points"][-1])]
        cases.append(e)
        e = copy.deepcopy(entry)
        e["points"][3]["month"] = "2030-01"
        cases.append(e)
        e = copy.deepcopy(entry)
        e["points"][0]["month"] = "2020-01"
        cases.append(e)
        e = copy.deepcopy(entry)
        e["points"][2]["value"] = float("inf")
        cases.append(e)
        e = copy.deepcopy(entry)
        e["points"][2]["value"] = -5
        cases.append(e)
        e = copy.deepcopy(entry)
        e["measure_type"] = "wholesale"
        cases.append(e)
        for candidate in cases:
            self.assertFalse(validate_forecast_entry(self.d, mid, candidate)[0])
            bad = copy.deepcopy(self.d)
            bad["forecasts"][mid] = candidate
            with self.assertRaises(ContractError):
                validate_contract(bad)
        bad = copy.deepcopy(self.d)
        bad["forecasts"]["unknown-model"] = copy.deepcopy(entry)
        with self.assertRaises(ContractError):
            validate_contract(bad)

    def test_optional_interval_field_is_ignored(self):
        bad = copy.deepcopy(self.d)
        mid = first_model(self.d)
        bad["forecasts"][mid]["interval"] = {"lower": [], "upper": []}
        validate_contract(bad)

    def test_trace_minimum_fields_and_consistency(self):
        for key in ("data_version", "method_version", "parameters_snapshot", "measure_type", "generated_at"):
            bad = copy.deepcopy(self.d)
            bad["trace"][key] = ""
            with self.assertRaises(ContractError):
                validate_contract(bad)
        bad = copy.deepcopy(self.d)
        bad["trace"]["measure_type"] = "wholesale"
        with self.assertRaises(ContractError):
            validate_contract(bad)
        bad = copy.deepcopy(self.d)
        bad["trace"]["data_version"] = "sample-other"
        with self.assertRaises(ContractError):
            validate_contract(bad)

    def test_validation_is_read_only(self):
        snapshot = copy.deepcopy(self.d)
        validate_contract(self.d)
        self.assertEqual(self.d, snapshot)

    def test_measure_isolation_reuses_existing_api(self):
        facts = self.d["sales"][:3]
        self.assertEqual(assert_same_measure(facts), self.d["meta"]["measure_type"])
        self.assertEqual(sum_volume(facts), sum(f["volume"] for f in facts))
        mixed = facts[:2] + [dict(facts[2], measure_type="wholesale")]
        with self.assertRaises(ValueError):
            assert_same_measure(mixed)
        with self.assertRaises(ValueError):
            sum_volume(mixed)


class DerivedViewTests(unittest.TestCase):
    def setUp(self):
        self.d = load_data()

    def test_derive_candidates_unfiltered_and_filtered(self):
        all_models = derive_candidates(self.d)
        self.assertEqual(len(all_models), len(self.d["models"]))
        category = CATEGORIES[0]
        maker = self.d["makers"][0]["name"]
        expected = [m for m in self.d["models"] if m["category"] == category and m["maker"] == maker]
        self.assertEqual(derive_candidates(self.d, category=category, maker=maker), expected)
        # 合法但交集为空时返回空列表（例如存在的另一厂商 + 不匹配的分类组合）。
        self.assertEqual(derive_candidates(self.d, category=CATEGORIES[5], maker=maker), [])
        all_models[0]["name"] = "被改写的名称"
        self.assertNotEqual(all_models[0]["name"], self.d["models"][0]["name"])

    def test_derive_candidates_rejects_invalid_filters(self):
        with self.assertRaises(ContractError):
            derive_candidates(self.d, category="跑车")
        with self.assertRaises(ContractError):
            derive_candidates(self.d, maker="清单外厂商")

    def test_no_http_endpoints_in_backend_sources(self):
        # 拼接构造，避免本测试文件自身成为静态扫描的误报来源。
        markers = (
            "/" + "api/", "do_" + "POST", "do_" + "PUT", "do_" + "DELETE",
            "Threading" + "HTTPServer", "Base" + "HTTPRequestHandler",
        )
        sources = sorted((ROOT / "src" / "carsell_app").glob("*.py")) + [ROOT / "tools" / "build_contract.py"]
        for path in sources:
            text = path.read_text(encoding="utf-8")
            for marker in markers:
                self.assertNotIn(marker, text, "%s 不应出现端点痕迹 %s" % (path.name, marker))


if __name__ == "__main__":
    unittest.main()
