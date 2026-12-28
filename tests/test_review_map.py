import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from examples.review_map import example
from ri.contracts import RIError
from ri.review_map import review_map


class ReviewMapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_clean_and_cli(self):
        manifest = example(self.root / "clean")
        result = review_map(manifest)
        self.assertEqual(result["status"], "MAPPED")
        db = self.root / "unused.sqlite3"
        output = subprocess.check_output([sys.executable, "-m", "ri", "--db", str(db),
                                          "review-map", str(manifest)], timeout=15)
        self.assertEqual(json.loads(output), result)
        self.assertFalse(db.exists())

    def test_opposition_survives_acceptance(self):
        manifest = example(self.root / "opposed", True)
        result = review_map(manifest)
        issues = {i["issue"] for i in result["issues"]}
        self.assertTrue({"COUNTEREVIDENCE", "OBJECTION", "DISAGREEMENT"} <= issues)
        process = subprocess.run([sys.executable, "-m", "ri", "review-map", str(manifest)],
                                 capture_output=True, timeout=15)
        self.assertEqual(process.returncode, 1)

    def test_stale_bytes_and_traversal(self):
        manifest = example(self.root / "stale")
        paper = manifest.parent / "paper.tex"
        paper.write_bytes(paper.read_bytes() + b"changed")
        with self.assertRaisesRegex(RIError, "stale asset"):
            review_map(manifest)
        row = json.loads(manifest.read_bytes())
        row["manuscript"]["path"] = "../outside.tex"
        manifest.write_text(json.dumps(row), encoding="utf-8")
        with self.assertRaisesRegex(RIError, "asset path"):
            review_map(manifest)

    def test_missing_decision_and_duplicate_review(self):
        from ri.contracts import digest

        manifest = example(self.root / "missing")
        row = json.loads(manifest.read_bytes())
        decisions = manifest.parent / "decisions.json"
        data = json.loads(decisions.read_bytes())
        data["decisions"].pop()
        decisions.write_text(json.dumps(data), encoding="utf-8")
        row["decisions"]["sha256"] = digest(decisions.read_bytes())
        manifest.write_text(json.dumps(row), encoding="utf-8")
        self.assertIn("UNRESOLVED", {i["issue"] for i in review_map(manifest)["issues"]})
        row["reviews"].append(row["reviews"][0])
        manifest.write_text(json.dumps(row), encoding="utf-8")
        with self.assertRaises(RIError):
            review_map(manifest)

    def test_empty_evidence_and_duplicate_source(self):
        from ri.contracts import digest

        manifest = example(self.root / "empty")
        row = json.loads(manifest.read_bytes())
        proof = manifest.parent / "proof.txt"
        proof.write_bytes(b" \n")
        row["evidence"][0]["asset"]["sha256"] = digest(proof.read_bytes())
        manifest.write_text(json.dumps(row), encoding="utf-8")
        with self.assertRaisesRegex(RIError, "empty evidence"):
            review_map(manifest)

        manifest = example(self.root / "duplicate")
        row = json.loads(manifest.read_bytes())
        review_path = manifest.parent / "R2.json"
        review = json.loads(review_path.read_bytes())
        source = manifest.parent / "R2.txt"
        source.write_bytes((manifest.parent / "R1.txt").read_bytes().replace(b"\n", b"\r\n"))
        review["source"]["sha256"] = digest(source.read_bytes())
        review_path.write_text(json.dumps(review), encoding="utf-8")
        row["reviews"][1]["sha256"] = digest(review_path.read_bytes())
        manifest.write_text(json.dumps(row), encoding="utf-8")
        with self.assertRaisesRegex(RIError, "duplicate first-round"):
            review_map(manifest)
