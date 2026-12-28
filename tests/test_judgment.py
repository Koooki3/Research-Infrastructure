import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from examples.judgment import example
from examples.study import example as study_example
from ri.contracts import RIError
from ri.judgment import judgment
from ri.study import replay

DESIGN = Path(__file__).resolve().parents[1] / "examples" / "design.json"


class JudgmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "history.json"
        self.row = example()

    def check(self):
        self.path.write_text(json.dumps(self.row), encoding="utf-8")
        return judgment(self.path, DESIGN)

    def test_cli_and_distinctions(self):
        result = self.check()
        self.assertEqual([t["match"] for t in result["trials"]],
                         ["SINGLE_COMPATIBLE", "OVERLAP", "UNPREDICTED", "OVERLAP", "NO_RESULT"])
        self.assertEqual(result["trials"][1]["compatible"], ["frozen", "sign"])
        self.assertEqual(result["trials"][3]["phase"], "FRESH_DECLARED")
        self.assertEqual(result["scope"], "EXPLORATORY_ONLY")
        db = self.root / "unused.sqlite3"
        raw = subprocess.check_output([sys.executable, "-m", "ri", "--db", str(db),
                                       "judgment", str(self.path), "--design", str(DESIGN)], timeout=15)
        self.assertEqual(json.loads(raw), result)
        self.assertFalse(db.exists())

    def test_confirmation_requires_distinct_declared_context_and_sample(self):
        trial = self.row["trials"][3]
        for key, value in (("sample", "s2"), ("parent", "b"), ("variant", "other"),
                           ("task", "other"), ("budget_ms", 11), ("probe", "paired")):
            original = trial[key]
            trial[key] = value
            self.assertEqual(self.check()["trials"][3]["phase"], "UNVERIFIED_OR_REUSED")
            trial[key] = original
        self.row["trials"][1]["disposition"] = "discarded"
        self.assertEqual(self.check()["trials"][3]["phase"], "UNVERIFIED_OR_REUSED")
        self.row["trials"][1]["disposition"] = "kept"
        trial.update(status="method_failure", outcome=None)
        self.assertEqual(self.check()["trials"][3]["phase"], "NO_CONFIRMATION_RESULT")

    def test_later_discard_invalidates_selection(self):
        discarded = dict(self.row["trials"][1], id="discard", sample="s6", disposition="discarded")
        self.row["trials"].insert(3, discarded)
        self.assertEqual(self.check()["trials"][4]["phase"], "UNVERIFIED_OR_REUSED")

    def test_failure_groups_and_budget_decisions(self):
        self.row["trials"][4]["status"] = "infrastructure_failure"
        self.row["trials"][4]["task"] = "other"
        self.assertEqual(len(self.check()["groups"]), 2)
        review = self.row["review"]
        review["remaining_ms"] = 2
        self.assertEqual(self.check()["recommendation"], "PAUSE")
        review["changes_decision"] = False
        self.assertEqual(self.check()["recommendation"], "STOP")
        review["changes_decision"] = True
        review["remaining_ms"] = 3
        self.assertEqual(self.check()["recommendation"], "CONTINUE_TO_CHECKPOINT")

    def test_invalid_records(self):
        trial = self.row["trials"][0]
        for key, value in (("probe", "missing"), ("parent", "later"), ("outcome", None),
                           ("budget_ms", True), ("status", "unknown"), ("phase", "unknown"),
                           ("disposition", "unknown"), ("record", "")):
            original = trial[key]
            trial[key] = value
            self.assertRaises(RIError, self.check)
            trial[key] = original
        self.row["trials"][4]["outcome"] = "drift"
        self.assertRaises(RIError, self.check)
        self.row["trials"][4]["outcome"] = None
        self.row["trials"][1]["id"] = trial["id"]
        self.assertRaises(RIError, self.check)
        self.row["trials"][1]["id"] = "b"
        self.row["review"]["changes_decision"] = 1
        self.assertRaises(RIError, self.check)
        self.row["review"]["changes_decision"] = True
        self.row["design_sha256"] = "wrong"
        self.assertRaises(RIError, self.check)

    def test_optional_study_binding(self):
        result = self.check()
        assets = [self.root / f"asset{i}" for i in range(4)]
        for path in assets:
            path.write_text(path.name)
        row = study_example(*assets)
        row["plan"].update(design=result["design_sha256"], judgment=result["judgment_sha256"], controls=["direct"])
        path = self.root / "round.json"
        path.write_text(json.dumps(row))
        result = replay([path], [*assets, DESIGN, self.path], None)
        self.assertEqual(result["rounds"][0]["judgment"]["recommendation"], "CONTINUE_TO_CHECKPOINT")
        self.assertRaises(RIError, replay, [path], [*assets, DESIGN], None)
        self.path.write_text("{}")
        self.assertRaises(RIError, replay, [path], [*assets, DESIGN, self.path], None)
        row["plan"].pop("design")
        path.write_text(json.dumps(row))
        self.assertRaises(RIError, replay, [path], [*assets, DESIGN, self.path], None)
