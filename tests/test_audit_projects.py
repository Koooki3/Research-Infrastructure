import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from evaluation.audit_projects import audit, git


class ProjectAudit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        git(self.root, "init", "-q")
        self.cfg = dict(max_instruction_bytes=128, strict_instruction_inventory=True,
                        instruction_files=["AGENTS.md"], protected_paths=["work/", ".ri/"])
        self.write(".ewk.json", json.dumps(self.cfg))
        self.write("AGENTS.md", "Read README.md")
        self.write(".gitignore", "work/\n.ri/\nresults.tsv\n")
        self.write("README.md", "Study")
        self.write("docs/PROTOCOL.md", "Frozen plan")
        self.write("tests/test_ok.py", "assert True")
        self.write("src/check.py", "if not ok: raise AssertionError")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())

    def test_combined_bytes_and_inventory(self):
        self.assertEqual(audit(self.root), [])
        self.write("CLAUDE.md", "界" * 39)
        self.assertIn("strict instruction inventory mismatch", audit(self.root))
        self.cfg["instruction_files"].append("CLAUDE.md")
        self.write(".ewk.json", json.dumps(self.cfg))
        self.assertIn("combined instruction bytes exceed budget", audit(self.root))
        for cap in (True, 0, 512):
            self.write(".ewk.json", json.dumps(dict(self.cfg, max_instruction_bytes=cap)))
            self.assertIn("expected instruction budget in 1..256 bytes", audit(self.root))

    def test_git_precedence_and_tracked_results(self):
        self.write("nested/results.tsv", "local")
        git(self.root, "add", "-f", "nested/results.tsv")
        self.assertEqual(audit(self.root), ["tracked or unignored results.tsv"])
        self.write(".gitignore", "work/\n.ri/\nresults.tsv\n!nested/results.tsv\n")
        self.assertIn("missing repository ignore for nested/results.tsv", audit(self.root))

    def test_directory_exception_exposes_local_index(self):
        self.write("experiments/results.tsv", "local")
        self.assertEqual(audit(self.root), [])
        self.write(".gitignore", "work/\n.ri/\nresults.tsv\n!experiments/results.tsv\n")
        self.assertEqual(audit(self.root), ["tracked or unignored results.tsv"])

    def test_inherited_rules_and_protocol(self):
        self.write("child/README.md", "Child")
        self.write("child/docs/02-frozen-problem-statement.md", "  ")
        child = self.root / "child"
        self.assertEqual(audit(child), ["missing or empty docs/PROTOCOL.md"])
        self.write("child/docs/02-frozen-problem-statement.md", "Plan")
        self.assertEqual(audit(child), [])
        self.write(".gitignore", "work/\n.ri/\n/results.tsv\n")
        self.assertIn("missing repository ignore for child/results.tsv", audit(child))

    def test_optimized_cli_collects_all_failures(self):
        self.write("src/.gitignore", "*.py\n")
        self.write("src/check.py", "async def check(x):\n    assert (\n        x\n    )")
        self.write("child/README.md", "Child")
        self.write("child/docs/PROTOCOL.md", "Plan")
        self.write("child/src/bad.py", "def incomplete(")
        result = subprocess.run([sys.executable, "-B", "-O", "evaluation/audit_projects.py",
                                 str(self.root), str(self.root / "child")],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        first, second = map(json.loads, result.stdout.splitlines())
        self.assertIn("src/check.py:2: runtime assert", first["findings"][0])
        self.assertIn("bad.py", second["findings"][0])
