"""VBU-1 静态结构与契约登记检查（AC-BA-01/08、AC-BS-01）。"""

import os
import unittest

from backend import COMPONENTS, LAYERS, create_backend
from contracts.dispatch import ACTION_CAPABILITIES, CONTRACT_CATEGORIES, SEMANTIC_ACTIONS
from contracts.errors import ERROR_CATEGORIES
from store.domains import DOMAINS, STATE_MACHINES

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class StructureContractTests(unittest.TestCase):
    def setUp(self):
        self.backend = create_backend()

    def test_seven_contract_categories(self):
        self.assertEqual(len(CONTRACT_CATEGORIES), 7)
        self.assertEqual(
            set(CONTRACT_CATEGORIES),
            {"data-ingest", "forecast-start", "result-query", "actuals-backfill", "master-data", "report-export-subscription", "downstream-integration"},
        )
        for meta in CONTRACT_CATEGORIES.values():
            self.assertIn("direction", meta)
            self.assertTrue(meta["semantics"] and meta["constraints"])
        self.assertEqual(CONTRACT_CATEGORIES["downstream-integration"]["constraints"], "只读消费，V1.0 不回写业务系统（HB-9）")

    def test_twenty_eight_semantic_actions_all_have_capabilities(self):
        self.assertEqual(len(SEMANTIC_ACTIONS), 28)
        self.assertEqual(set(SEMANTIC_ACTIONS), set(ACTION_CAPABILITIES))
        for action, category in SEMANTIC_ACTIONS.items():
            self.assertIn(category, CONTRACT_CATEGORIES)
            component, handler, bm = ACTION_CAPABILITIES[action]
            self.assertIn(component, self.backend.capabilities)
            self.assertTrue(callable(getattr(self.backend.capabilities[component], handler)))
            self.assertTrue(bm.startswith("BM-"))

    def test_six_layers_eighteen_components_and_domains(self):
        self.assertEqual(len(LAYERS), 6)
        self.assertEqual(len(COMPONENTS), 18)
        self.assertEqual(len(DOMAINS), 7)
        self.assertEqual(len(STATE_MACHINES), 7)
        described = self.backend.describe()
        self.assertEqual(set(described["layers"]), set(LAYERS))
        self.assertEqual(set(described["semantic_actions"]), set(SEMANTIC_ACTIONS))
        self.assertEqual(set(described["domains"]), set(DOMAINS))

    def test_components_files_exist_and_no_frontend_views(self):
        for path in COMPONENTS.values():
            for part in path.split(" + "):
                self.assertTrue(os.path.exists(os.path.join(ROOT, part)), part)
        forbidden = ("index.html", ".css", ".tsx", ".jsx")
        for current, _dirs, files in os.walk(ROOT):
            if ".git" in current or "__pycache__" in current:
                continue
            for name in files:
                self.assertFalse(name.endswith(forbidden), name)

    def test_error_categories_and_transport_status(self):
        self.assertEqual(len(ERROR_CATEGORIES), 7)
        status = self.backend.transport_status()
        self.assertEqual(status["mode"], "contract-unavailable")
        self.assertEqual(status["category"], "contract-unavailable")
        self.assertEqual(status["detail"], "契约未配置")
        self.assertEqual(status["endpoints"], {})

    def test_unregistered_action_and_direction(self):
        result = self.backend.request("not.registered", {}, None)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["category"], "contract-unavailable")
        bad = self.backend.dispatch("data-ingest", "forecast.start", {}, None)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"]["category"], "contract-unavailable")

    def test_dispatch_is_mechanism_not_physical_contract(self):
        result = self.backend.request("master.query", {"kind": "measures"}, self._actor())
        self.assertEqual(result["mode"], "mechanism-dispatch")
        self.assertIn("契约未配置", result["notice"])

    @staticmethod
    def _actor():
        from contracts.dispatch import SEMANTIC_ACTIONS
        from governance.authz_audit import Actor

        return Actor(name="structure-check", permissions=frozenset(SEMANTIC_ACTIONS), sensitive=True)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
