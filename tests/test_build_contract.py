"""BD-S6 / BD-VP-05 · 生成入口的默认只校验、显式写出、确定性与无破坏检查。"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import build_contract  # noqa: E402
from carsell_app.contract import validate_contract  # noqa: E402
from carsell_app.forecast import METHOD_VERSION  # noqa: E402

DATA_FILE = ROOT / "data" / "carsell.sample.json"


class BuildContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.source = self.work / "source.json"
        shutil.copyfile(DATA_FILE, self.source)
        self.before = self.source.read_bytes()

    def out_args(self, target):
        return [
            "--source", str(self.source),
            "--out", str(target),
            "--generated-at", "2026-12-30",
            "--method", "seasonal_naive",
        ]

    def test_default_mode_is_check_and_writes_nothing(self):
        self.assertEqual(build_contract.main(["--source", str(self.source)]), 0)
        self.assertEqual(build_contract.main(["--source", str(self.source), "--check"]), 0)
        self.assertEqual(self.source.read_bytes(), self.before)
        self.assertEqual(sorted(p.name for p in self.work.iterdir()), ["source.json"])

    def test_check_failure_does_not_write_and_reports_first_violation(self):
        bad = json.loads(self.before.decode("utf-8"))
        bad["categories"] = bad["categories"][:-1] + ["跑车"]
        self.source.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(build_contract.main(self.out_args(self.work / "out.json")), 1)
        self.assertFalse((self.work / "out.json").exists())

    def test_out_is_deterministic_and_valid(self):
        first, second = self.work / "first.json", self.work / "second.json"
        self.assertEqual(build_contract.main(self.out_args(first)), 0)
        self.assertEqual(build_contract.main(self.out_args(second)), 0)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        out = json.loads(first.read_text(encoding="utf-8"))
        validate_contract(out)
        self.assertEqual(out["meta"]["data_version"], "sample-2026-12-30")
        self.assertEqual(out["trace"]["method_version"], METHOD_VERSION)
        snapshot = json.loads(out["trace"]["parameters_snapshot"])
        self.assertEqual(snapshot["method"], "seasonal_naive")
        self.assertEqual(snapshot["period"], 12)
        self.assertEqual(snapshot["horizon"], 12)
        self.assertEqual(snapshot["min_history"], 12)
        self.assertEqual(snapshot["measure_type"], out["meta"]["measure_type"])
        self.assertEqual(build_contract.main(["--source", str(first), "--check"]), 0)
        self.assertEqual(self.source.read_bytes(), self.before)

    def test_out_cannot_overwrite_source(self):
        self.assertEqual(build_contract.main(self.out_args(self.source)), 1)
        self.assertEqual(self.source.read_bytes(), self.before)

    def test_data_version_override_is_traceable(self):
        target = self.work / "versioned.json"
        args = self.out_args(target) + ["--data-version", "sample-new-version"]
        self.assertEqual(build_contract.main(args), 0)
        out = json.loads(target.read_text(encoding="utf-8"))
        validate_contract(out)
        self.assertEqual(out["meta"]["data_version"], "sample-new-version")
        self.assertEqual(out["trace"]["data_version"], "sample-new-version")


if __name__ == "__main__":
    unittest.main()
