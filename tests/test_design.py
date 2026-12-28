import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from examples.paired_shift import check, obstruction
from ri.contracts import RIError, digest
from ri.design import design

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "design.json"


class DesignTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "spec.json"
        self.spec = json.loads(EXAMPLE.read_bytes())
        self.probes = self.spec["probes"]

    def run_design(self):
        self.path.write_bytes(json.dumps(self.spec).encode())
        return design(self.path)

    def test_cli_and_construction(self):
        db = self.path.with_suffix(".sqlite3")
        actual = json.loads(subprocess.check_output(
            [sys.executable, "-m", "ri", "--db", str(db), "design", str(EXAMPLE)]))
        self.assertFalse(db.exists())
        self.assertTrue(actual["advisory_only"])
        self.assertEqual(actual["design_sha256"], digest(EXAMPLE.read_bytes()))
        self.assertEqual(actual["probe"], "paired")
        observed = check()
        self.assertEqual(observed["cases"], 125)
        self.assertEqual(observed["null"]["refit"], 1)
        self.assertEqual(observed["shift"]["residual"], observed["shift"]["direct"])
        for name in self.spec["hypotheses"]:
            null, shift = observed["null"][name], observed["shift"][name]
            outcome = "drift" if null != 3 else "negative" if shift < null else "zero" if shift == null else "other"
            self.assertEqual(actual["probes"]["paired"]["branches"][outcome]["hypotheses"], [name])

    def test_matching_bound_and_estimator(self):
        for n in range(1, 7):
            worlds = [(y, s) for y in range(n + 1) for s in range(n + 1)]
            for view in (sum, lambda w: (sum(w), w[0])):
                radius, (a, b), rule = obstruction(worlds, view, lambda w: w[1])
                self.assertEqual(view(a), view(b))
                self.assertEqual(b[1] - a[1], 2 * radius)
                self.assertEqual(max(abs(rule[view(w)] - w[1]) for w in worlds), radius)
                self.assertEqual(radius, n / 2 if view is sum else 0)
        self.assertRaises(ValueError, obstruction, [], sum, sum)

    def test_overlap_budget_and_ties(self):
        self.spec["budget_ms"] = 1
        self.assertEqual(self.run_design()["probe"], "null_only")
        self.probes["null_only"]["predictions"]["refit"].append("still")
        self.assertEqual(self.run_design()["reason"], "no_guaranteed_split")
        self.spec["budget_ms"] = 5
        self.probes["a"] = dict(self.probes["paired"], cost_ms=4)
        self.assertEqual(self.run_design()["probe"], "paired")
        self.probes["a"]["cost_ms"] = 3
        self.assertEqual(self.run_design()["probe"], "a")
        self.spec["budget_ms"] = 1
        del self.probes["null_only"], self.probes["repeat"]
        self.assertEqual(self.run_design()["reason"], "over_budget")

    def test_same_action(self):
        self.spec["hypotheses"]["sign"]["action"] = "repair_update"
        self.assertEqual(self.run_design()["probe"], "null_only")
        self.spec["hypotheses"]["refit"]["action"] = "repair_update"
        self.assertEqual(self.run_design()["reason"], "same_action")
        self.assertIsNone(self.run_design()["probe"])

    def test_bad_inputs(self):
        for invalid in [[], [False], ["a", "a"], "a", [[]]]:
            self.probes["paired"]["predictions"]["refit"] = invalid
            self.assertRaises(RIError, self.run_design)
        del self.probes["paired"]["predictions"]["refit"]
        self.assertRaises(RIError, self.run_design)
        del self.probes["paired"]
        self.probes["repeat"]["cost_ms"] = True
        self.assertRaises(RIError, self.run_design)
        self.path.write_bytes(b'{"a":1,"a":2}')
        self.assertRaises(RIError, design, self.path)
