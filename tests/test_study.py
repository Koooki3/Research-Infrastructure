import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from examples.study import example
from ri.contracts import RIError, digest, identity
from ri.study import replay


class StudyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.assets = [root / str(i) for i in range(6)]
        for path in self.assets:
            path.write_text(path.name)
        self.row = example(*self.assets[:4])
        self.plan = self.row["plan"]
        self.path = root / "study.json"
        self.runs = self.row["attempts"]

    def check(self, checkpoint=None):
        refs = []
        for i, run in enumerate(self.runs):
            path = self.path.with_suffix(f".run{i}")
            path.write_bytes(json.dumps(run).encode())
            refs.append(digest(path.read_bytes()))
            if path not in self.assets:
                self.assets.append(path)
        self.path.write_text(json.dumps(dict(self.row, attempts=refs)))
        return replay([self.path], self.assets, checkpoint)["rounds"][0]

    def add(self, phase="primary", failure=None):
        run = dict(parent=self.check()["head"], id=str(len(self.runs)), phase=phase,
                   candidate=self.plan["code"], cost_ms=1000,
                   failure=failure, exit_code=int(bool(failure)),
                   pairs=[] if failure else [[i, 2, 1] for i in self.plan[phase]])
        self.runs.append(run)
        return run

    def test_competing_explanations(self):
        self.plan["controls"] = ["shortcut", "direct"]
        for pair in self.add()["pairs"]:
            pair.extend([2, 2])
        confirm = self.add("confirm")
        for pair in confirm["pairs"]:
            pair.extend([2, 2])
        self.assertEqual(self.check()["decisions"][-1]["decision"], "REVIEW")
        confirm["pairs"][-1][-1] = 1
        last = self.check()["decisions"][-1]
        self.assertEqual(last["decision"], "DISCARD")
        self.assertEqual(last["below_threshold"], ["direct"])
        self.assertEqual(last["by_reference"], dict(baseline=1, shortcut=1, direct=0))
        self.row["review"] = dict(parent=self.check()["head"], decision="RETAIN",
                                  reason="beats baseline", next_step="submit")
        self.assertRaises(RIError, self.check)

    def test_design_handoff(self):
        path = self.assets[-1]
        raw = (Path(__file__).resolve().parents[1] / "examples" / "design.json").read_bytes()
        self.plan["design"] = digest(raw)
        self.plan["controls"] = ["direct", "extra"]
        self.assertRaises(RIError, self.check)
        path.write_bytes(raw)
        head = self.check()["head"]
        self.plan["controls"] = ["extra"]
        self.assertRaises(RIError, self.check)
        self.plan["controls"] = ["direct", "extra"]
        spec = json.loads(raw)
        spec["probes"] = {"repeat": spec["probes"]["repeat"]}
        path.write_bytes(json.dumps(spec).encode())
        self.assertRaises(RIError, self.check, head)
        self.plan["design"] = digest(path.read_bytes())
        self.assertRaises(RIError, self.check)

    def test_control_integrity(self):
        for invalid in (None, [], "direct", ["baseline"], ["bad name"], [{}], ["x", "x"]):
            self.plan["controls"] = invalid
            self.assertRaises(RIError, self.check)
        self.plan["controls"] = ["direct"]
        self.plan["metric"]["direction"] = "max"
        self.add(failure="execution")
        first = self.add()
        self.assertRaises(RIError, self.check)
        for pair in first["pairs"]:
            pair.append(0)
        self.assertEqual(self.check()["decisions"][-1]["decision"], "DISCARD")
        second = self.add()
        for pair in second["pairs"]:
            pair[2] = 3
            pair.append(0)
        self.assertEqual(self.check()["decisions"][-1]["decision"], "KEEP")
        for pos in (1, 3):
            second["pairs"][0][pos] += 1
            self.assertRaises(RIError, self.check)
            second["pairs"][0][pos] -= 1

    def test_baseline_is_frozen_without_optional_controls(self):
        self.add()
        next_run = self.add()
        next_run["pairs"][0][2] = 0
        self.assertEqual(self.check()["decisions"][-1]["decision"], "DISCARD")
        next_run["pairs"][0][1] = 3
        self.assertRaisesRegex(RIError, "reference", self.check)

    def test_asset_changes_after_hashing(self):
        self.check()

        def inputs():
            yield from self.assets
            path = self.assets[0]
            before = path.stat()
            path.write_bytes(b"X")
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

        self.assertRaisesRegex(RIError, "changed during replay", replay, [self.path], inputs(), None)

    def test_extreme_pair_cannot_round_up_to_threshold(self):
        self.plan["min_effect"] = 1e100
        self.add()["pairs"] = [[1, 10**100, 5e-324], [2, 1e100, 0]]
        self.assertEqual(self.check()["decisions"][0]["decision"], "DISCARD")

    def test_cli(self):
        head = self.check()["head"]
        args = [sys.executable, "-m", "ri", "--db", str(self.path.parent / "unused"),
                "study", str(self.path), "--checkpoint", head]
        for path in self.assets:
            args.extend(["--asset", str(path)])
        result = subprocess.check_output(args, timeout=15)
        self.assertEqual(json.loads(result)["scope"], "EXPLORATORY_ONLY")
        self.assertFalse((self.path.parent / "unused").exists())
        self.assets[0].write_text("changed")
        self.assertRaises(RIError, self.check)

    def test_confirmation(self):
        self.add()
        run = self.add("confirm")
        state = self.check()
        self.assertEqual([d["decision"] for d in state["decisions"]], ["KEEP", "REVIEW"])
        self.add()
        self.assertRaises(RIError, self.check)
        self.runs.pop()
        run["candidate"] = self.plan["data"]
        self.assertRaises(RIError, self.check)

    def test_receipt_and_retention(self):
        self.add()
        self.row["review"] = dict(parent=self.check()["head"], decision="RETAIN",
                                  reason="replicated", next_step="submit")
        self.assertRaises(RIError, self.check)
        review = self.row["review"]
        self.row["review"] = None
        self.add("confirm")
        review["parent"] = self.check()["head"]
        self.row["review"] = review
        self.assertTrue(self.check()["closed"])
        with self.assertRaisesRegex(RIError, "terminated"):
            replay([self.path, self.path.with_suffix(".next")], self.assets, None)
        self.assets[-1].write_text("{}")
        self.assertRaises(RIError, replay, [self.path], self.assets, None)

    def test_history(self):
        head = self.check()["head"]
        self.add()
        self.row["review"] = dict(parent=self.check(head)["head"], decision="REVISE", reason="revise", next_step="replicate")
        previous = self.check()["head"]
        path = self.path.with_suffix(".next")
        row = example(*self.assets[:4])
        row["plan"]["parent"] = previous
        for valid in (False, True):
            if valid:
                row["plan"].update(primary=[5, 6], confirm=[7, 8])
            path.write_text(json.dumps(row))
            if valid:
                self.assertEqual(len(replay([self.path, path], self.assets, previous)["rounds"]), 2)
            else:
                self.assertRaises(RIError, replay, [self.path, path], self.assets, previous)
        self.plan["budget_ms"] += 1
        self.assertRaises(RIError, self.check)
        self.runs.clear()
        self.row["review"] = None
        self.assertRaises(RIError, self.check, head)

    def test_failures_and_limits(self):
        first = self.add(failure="environment")
        self.add(failure="environment")
        state = self.check()
        self.assertEqual((state["spent_ms"], state["stop"]), (2000, "environment"))
        self.assertIsNone(state["decisions"][0]["effect"])
        self.add()
        self.assertRaises(RIError, self.check)
        self.runs[:] = [first]
        first["pairs"] = [[1, 1, 1]]
        self.assertRaises(RIError, self.check)
        self.runs.clear()
        self.add()["cost_ms"] = 3001
        self.assertIsNone(self.check()["primary_candidate"])
        self.assertEqual(self.check()["stop"], "budget")

    def test_bounded_selection(self):
        for direction, a, b in itertools.product(("min", "max"), range(4), range(4)):
            self.runs.clear()
            self.plan["metric"]["direction"] = direction
            self.add()["pairs"] = [[1, 2, a], [2, 2, b]]
            expected = max(a, b) <= 1 if direction == "min" else min(a, b) >= 3
            self.assertEqual(self.check()["primary_candidate"] is not None, expected)

    def test_decimal_threshold_and_stop(self):
        self.plan["min_effect"] = 0.1
        self.add()["pairs"] = [[1, 0.3, 0.2], [2, 1, 0]]
        self.assertEqual(self.check()["decisions"][0]["decision"], "KEEP")
        self.add(failure="contamination")
        self.assertEqual(self.check()["stop"], "contamination")
        self.add()
        self.assertRaises(RIError, self.check)

    def test_terminal_review_and_attempt_limit(self):
        self.plan["max_attempts"] = 1
        self.add()
        self.assertEqual(self.check()["stop"], "budget")
        self.add()
        self.assertRaises(RIError, self.check)
        self.runs.pop()
        self.row["review"] = dict(parent=self.check()["head"], decision="STOP",
                                  reason="insufficient budget", next_step="archive")
        self.assertTrue(self.check()["closed"])
        with self.assertRaisesRegex(RIError, "terminated"):
            replay([self.path, self.path.with_suffix(".next")], self.assets, None)

    def test_bad_inputs(self):
        for key, value in (("primary", [1, True]), ("confirm", [2, 3]), ("primary", [1, 1]),
                           ("max_attempts", True), ("budget_ms", 0), ("min_effect", 0), ("limits", " ")):
            old = self.plan[key]
            self.plan[key] = value
            self.assertRaises(RIError, self.check)
            self.plan[key] = old
        self.add("confirm")
        self.assertRaises(RIError, self.check)
        self.runs.clear()
        run = self.add()
        run["pairs"].reverse()
        self.assertRaises(RIError, self.check)
        self.assertEqual(run["parent"], identity(self.plan))
