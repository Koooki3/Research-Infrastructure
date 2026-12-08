import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ri.contracts import Decision, Lease, Protocol, RIError, canonical, digest, from_json
from ri.ledger import Ledger
from ri.runner import adjudicate, run


class LedgerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.time = 100.0
        self.db = Ledger(self.root / "ri.sqlite3", lambda: self.time)
        self.db.init("algorithm")
        self.question = self.db.question("What improves this metric?")
        self.hypothesis = self.db.hypothesis(self.question, "Improve", "Decline", "Chance")
        self.protocol = Protocol((1, 2), "max", 2, -2, 3, 4, 2)
        self.evaluator = b"def score(config, dataset, seed): return config + dataset + seed\n"
        self.trial = self.freeze()

    def freeze(self, **overrides):
        inputs = {"evaluator": self.evaluator, "dataset": b"0", "baseline": b"1", "candidate": b"4"}
        inputs.update(overrides)
        return self.db.freeze(self.hypothesis, self.protocol, **inputs)

    def test_identity_and_independent_inputs(self):
        self.assertEqual(self.trial, self.freeze())
        for field, value in {"evaluator": b"# new", "dataset": b"2", "baseline": b"2",
                             "candidate": b"5"}.items():
            with self.subTest(field=field):
                self.assertNotEqual(self.trial, self.freeze(**{field: value}))
        with self.assertRaises(RIError):
            self.freeze(candidate=b"1")
        self.assertEqual(self.db.inputs(self.trial)[1]["candidate"], b"4")

    def test_hypothesis_parent_must_belong_to_question(self):
        other = self.db.question("A separate question")
        with self.assertRaises(RIError):
            self.db.hypothesis(other, "Improve", "Decline", "Chance", self.hypothesis)

    def test_atomic_acquisition_across_connections(self):
        workers = 8
        barrier = threading.Barrier(workers)

        def acquire(index):
            barrier.wait(timeout=5)
            return self.db.acquire(self.trial, f"worker-{index}")

        with ThreadPoolExecutor(max_workers=workers) as executor:
            leases = list(executor.map(acquire, range(workers)))
        self.assertEqual(sum(item is not None for item in leases), 1)

    def test_expiry_fencing_and_budget(self):
        first = self.db.acquire(self.trial, "first")
        self.assertIsNotNone(first)
        self.time = first.expires_at
        second = self.db.acquire(self.trial, "second")
        self.assertEqual(second.generation, 2)
        with self.assertRaisesRegex(RIError, "fenced"):
            self.db.complete(first, b"{}")
        with self.assertRaisesRegex(RIError, "fenced"):
            self.db.complete(Lease(self.trial, 2, "guessed-token", second.expires_at), b"{}")
        self.time = second.expires_at
        self.assertIsNone(self.db.acquire(self.trial, "third"))
        self.assertEqual(self.db.status()["trials"][0]["state"], Decision.BLOCKED)

    def test_append_only_and_atomic_rollback(self):
        with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
            with self.db.transaction() as db:
                db.execute("UPDATE trials SET spec = '{}' ")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.freeze("missing", self.protocol, evaluator=self.evaluator, dataset=b"42",
                           baseline=b"5", candidate=b"6")
        with self.db.transaction(write=False) as db:
            self.assertIsNone(db.execute("SELECT id FROM artifacts WHERE id=?", (digest(b"42"),)).fetchone())

    def test_substitution_and_evidence_overwrite(self):
        with self.assertRaisesRegex(RIError, "digest"):
            run(self.db, self.trial, "worker", digest(b"fake"))
        lease = self.db.acquire(self.trial, "worker")
        raw = canonical({"outcome": "ok", "scores": [[1, 1, 3], [2, 1, 3]]}).encode()
        self.assertEqual(self.db.complete(lease, raw), Decision.PROMOTE)
        self.time = lease.expires_at
        self.assertEqual(self.db.complete(lease, raw), Decision.PROMOTE)
        with self.assertRaisesRegex(RIError, "cannot be replaced"):
            self.db.complete(lease, b"{}")
        self.assertEqual(self.db.evidence(self.trial)["result"]["evidence"], digest(raw))

    def test_real_evaluator_timeout(self):
        evaluator = b"import time\ndef score(config, dataset, seed): time.sleep(60)\n"
        self.protocol = Protocol((1, 2), "max", 1, None, 1, 1, 1)
        key = self.freeze(evaluator=evaluator)
        self.assertEqual(run(self.db, key, "worker", digest(evaluator)), Decision.INVALID)
        self.assertEqual(self.db.evidence(key)["observation"]["outcome"], "timeout")

    def test_paired_arms_use_separate_python_state(self):
        evaluator = b"""seen = None
def score(config, dataset, seed):
    global seen
    if seen is not None and seen != config:
        raise RuntimeError('configuration leaked across arms')
    seen = config
    return config
"""
        key = self.freeze(evaluator=evaluator)
        self.assertEqual(run(self.db, key, "worker", digest(evaluator)), Decision.PROMOTE)
        self.assertEqual(self.db.evidence(key)["observation"]["scores"], [[1, 1, 4], [2, 1, 4]])

    def test_process_exit_before_completion_recovers(self):
        child = """
import os, sys
from pathlib import Path
from ri.ledger import Ledger
db = Ledger(Path(sys.argv[1]), lambda: 100.0)
assert db.acquire(sys.argv[2], 'crashed-worker')
os._exit(27)
"""
        process = subprocess.run([sys.executable, "-c", child, str(self.db.path), self.trial],
                                 timeout=10, check=False)
        self.assertEqual(process.returncode, 27)
        self.assertEqual(self.db.status()["trials"][0]["state"], "RUNNING")
        self.time += self.protocol.timeout_seconds + 5
        self.assertEqual(run(self.db, self.trial, "replacement", digest(self.evaluator)), Decision.PROMOTE)
        report = self.db.evidence(self.trial)
        self.assertEqual([a["worker"] for a in report["attempts"]], ["crashed-worker", "replacement"])
        self.assertEqual(report["result"]["generation"], 2)

    def test_cli_demo_idempotent(self):
        argv = [sys.executable, "-m", "ri", "--db", str(self.root / "example.sqlite3"), "demo"]
        first = json.loads(subprocess.check_output(argv, timeout=15))
        second = json.loads(subprocess.check_output(argv, timeout=15))
        self.assertEqual(first, second)
        self.assertEqual(first["result"]["decision"], "PROMOTE")
        self.assertEqual(len(first["attempts"]), 1)


class ContractTests(unittest.TestCase):
    def test_decisions_and_invalid_results(self):
        protocol = Protocol((1, 2), "min", 2, -2, 1, 1, 1)
        for scores, expected in (
            ([[1, 3, 1], [2, 3, 1]], Decision.PROMOTE),
            ([[1, 1, 3], [2, 1, 3]], Decision.FALSIFIED),
            ([[1, 1, 1], [2, 1, 1.5]], Decision.REJECT),
            ([[1, 3, 1], [2, 1, 3]], Decision.INCONCLUSIVE),
            ([[1, 3, 1], [1, 3, 1]], Decision.INVALID),
            ([[1, 3, 1]], Decision.INVALID),
            ([[True, 3, 1], [2, 3, 1]], Decision.INVALID),
        ):
            with self.subTest(scores=scores):
                raw = canonical({"outcome": "ok", "scores": scores}).encode()
                self.assertEqual(adjudicate(protocol, raw), expected)
        with self.assertRaisesRegex(RIError, "duplicate"):
            from_json('{"seeds": [], "seeds": [1, 2]}')


if __name__ == "__main__":
    unittest.main()
