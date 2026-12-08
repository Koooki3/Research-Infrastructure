import tempfile
import threading
import unittest
import subprocess
import sys
import random
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ri.campaign import Campaigns, DataPurpose, Sensitivity
from ri.campaign_runner import execute, recover
from ri.contracts import Protocol, RIError, canonical, digest, from_json
from ri.execution_contract import environment_id, evaluator_contract
from ri.ledger import Ledger
from ri.receipts import ExecutionReceipt
from ri.runner import measure_campaign


class CampaignTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.now = 1000
        self.ledger = Ledger(self.folder / "research.sqlite3", lambda: self.now)
        self.ledger.init("algorithm")
        self.hypothesis = self.ledger.hypothesis(self.ledger.question("Can the candidate increase score?"),
                                                 "Paired increase", "Paired decline", "Random fluctuation")
        self.campaigns = Campaigns(self.ledger)
        self.key = bytes(range(32))
        self.initial = b'{"value":0}'
        self.evaluator = b"def score(config, dataset, seed): return config['value'] + dataset + seed\n"
        self.protocol = Protocol((1, 2), "max", 1, -1, 2, 4, 2)
        self.execution = {"runner": "fixture", "contract": evaluator_contract(), "environment": environment_id()}
        self.campaign = self.make_campaign()

    def make_campaign(self, **kwargs):
        protocol = kwargs.pop("protocol", self.protocol)
        config = {"key": self.key, "evaluator": self.evaluator, "dataset": b"0", "initial": self.initial,
                  "budget_ms": 6000, "deadline": 2000, **kwargs}
        return self.campaigns.create(self.hypothesis, protocol, **config)

    def propose(self, value, campaign=None):
        campaign = self.campaign if campaign is None else campaign
        baseline = self.campaigns.status(campaign)["incumbent"]
        return self.campaigns.propose(campaign, canonical({"value": value}).encode(), "paired hypothesis",
                                      expected=baseline, expected_revision=self.campaigns.status(campaign)["sequence"])

    def acquire(self, trial):
        return self.campaigns.acquire(trial, "fixture", self.execution, self.key)

    def receipt(self, lease, source=None, *, alter=False):
        inputs = self.campaigns.inputs(lease.trial)
        if source is None:
            source = from_json(measure_campaign(inputs.protocol, inputs.artifacts, self.folder / "scratch"))
        if alter:
            source["scores"][0][2] += 1
        return ExecutionReceipt(inputs.campaign, lease.trial, lease.run, lease.generation, inputs.hashes,
                                self.execution, 50, source).seal(self.key)

    def test_forged_and_tampered_results_cannot_promote(self):
        trial = self.propose(4)
        lease = self.acquire(trial)
        with self.assertRaisesRegex(RIError, "receipt envelope"):
            self.campaigns.settle(lease, b'{"outcome":"ok","scores":[[1,0,100],[2,0,100]]}', self.key)
        with self.assertRaisesRegex(RIError, "raw arms"):
            self.campaigns.settle(lease, self.receipt(lease, alter=True), self.key)
        receipt = self.receipt(lease)
        forged = from_json(receipt)
        forged["payload"] = forged["payload"].replace('"elapsed_ms":50', '"elapsed_ms":51')
        with self.assertRaisesRegex(RIError, "authentication failed"):
            self.campaigns.settle(lease, canonical(forged).encode(), self.key)
        self.assertEqual(self.campaigns.status(self.campaign)["incumbent"], digest(self.initial))
        self.assertEqual(self.campaigns.settle(lease, receipt, self.key)["disposition"], "PROMOTED")

    def test_campaign_freeze_revisions_and_legacy_launches(self):
        trial = self.propose(2)
        inputs = self.campaigns.inputs(trial)
        self.assertEqual(inputs.artifacts["evaluator"], self.evaluator)
        self.assertEqual(inputs.hashes["protocol"], self.campaigns.status(self.campaign)["frozen_protocol"])
        with self.assertRaisesRegex(RIError, "stop the prior campaign"):
            self.make_campaign(parent=self.campaign, reason="new validation protocol")
        self.campaigns.stop(self.campaign, self.key, "protocol revision")
        revision = self.make_campaign(parent=self.campaign, dataset=b"1", reason="new validation protocol")
        self.assertNotEqual(inputs.hashes["protocol"], self.campaigns.status(revision)["frozen_protocol"])
        self.assertEqual(self.campaigns.inputs(trial).artifacts["dataset"], b"0")
        self.assertEqual(self.campaigns.status(self.campaign)["state"], "CLOSED")
        with self.assertRaisesRegex(RIError, "unknown trial"):
            self.ledger.acquire(trial, "legacy")

    def test_budget_reservation_property_over_expiry_and_new_proposals(self):
        rng = random.Random(147)
        budget = 6000
        active = []
        charged = 0
        for value in range(1, 21):
            self.now += rng.randrange(4)
            expired = [until for until in active if until <= self.now]
            charged += len(expired) * 2000
            active = [until for until in active if until > self.now]
            trial = self.propose(value)
            if charged + 2000 * (len(active) + 1) <= budget:
                self.acquire(trial)
                active.append(self.now + 7)
            else:
                with self.assertRaisesRegex(RIError, "budget exhausted"):
                    self.acquire(trial)
            state = self.campaigns.status(self.campaign)
            self.assertEqual((state["reserved_ms"], state["charged_ms"]), (len(active) * 2000, charged))
            self.assertGreaterEqual(state["remaining_ms"], 0)

    def test_budget_applies_across_concurrent_distinct_trials(self):
        campaign = self.make_campaign(budget_ms=2000)
        trials = [self.propose(index, campaign) for index in range(1, 6)]
        barrier = threading.Barrier(len(trials))

        def claim(trial):
            barrier.wait(timeout=5)
            try:
                return self.acquire(trial)
            except RIError as error:
                self.assertIn("budget exhausted", str(error))
                return None

        with ThreadPoolExecutor(max_workers=len(trials)) as executor:
            leases = list(executor.map(claim, trials))
        self.assertEqual(sum(lease is not None for lease in leases), 1)
        self.assertEqual(self.campaigns.status(campaign)["reserved_ms"], 2000)
        self.now += 8
        self.assertEqual(self.campaigns.status(campaign)["charged_ms"], 2000)
        with self.assertRaisesRegex(RIError, "budget exhausted"):
            self.acquire(self.propose(88, campaign))

    def test_overrun_is_not_retryable_even_when_child_timed_out(self):
        trial = self.propose(4)
        lease = self.acquire(trial)
        inputs = self.campaigns.inputs(trial)
        raw = from_json(measure_campaign(inputs.protocol, inputs.artifacts, self.folder / "scratch"))
        raw["outcome"], raw["scores"] = "timeout", None
        raw["arms"]["baseline"]["outcome"] = "timeout"
        raw["arms"]["baseline"]["runs"][0]["outcome"] = "timeout"
        signed = ExecutionReceipt(inputs.campaign, trial, lease.run, lease.generation, inputs.hashes,
                                  self.execution, 2500, raw).seal(self.key)
        result = self.campaigns.settle(lease, signed, self.key)
        self.assertEqual(result["disposition"], "BUDGET_OVERRUN")
        self.assertEqual(result["charged_ms"], 2500)
        with self.assertRaisesRegex(RIError, "terminal"):
            self.acquire(trial)

    def test_research_grant_cannot_be_reset_by_a_new_campaign_or_revision(self):
        other = self.make_campaign(reason="other campaign under the same implicit grant")
        for candidate in (5, 6, 7):
            self.acquire(self.propose(candidate))
        with self.assertRaisesRegex(RIError, "research grant budget exhausted"):
            self.acquire(self.propose(2, other))
        self.campaigns.stop(self.campaign, self.key, "allow explicit revision")
        revision = self.make_campaign(parent=self.campaign, reason="revision", dataset=b"12")
        with self.assertRaisesRegex(RIError, "research grant budget exhausted"):
            self.acquire(self.propose(2, revision))
        replacement = self.campaigns.authorize(self.key, budget_ms=10_000, deadline=2100, purpose="different grant")
        with self.assertRaisesRegex(RIError, "already has a frozen research grant"):
            self.make_campaign(grant=replacement)
        grant = self.campaigns.status(revision)["grant"]["id"]
        with self.assertRaisesRegex(RIError, "incorrect research authority"):
            self.campaigns.extend_grant(grant, bytes(32), budget_ms=8000, deadline=2100, reason="unauthorized")
        self.campaigns.extend_grant(grant, self.key, budget_ms=8000, deadline=2100, reason="approved additional work")
        self.assertEqual(self.campaigns.status(revision)["grant"]["reserved_ms"], 6000)
        self.acquire(self.propose(99, revision))

    def test_content_aba_does_not_restore_the_old_incumbent_revision(self):
        sign = self.folder / "slope.txt"
        sign.write_text("1")
        evaluator = f"""from pathlib import Path
def score(config, dataset, seed):
    return int(Path({str(sign)!r}).read_text()) * config['value'] + seed
""".encode()
        campaign = self.make_campaign(evaluator=evaluator)
        delayed = self.acquire(self.propose(4, campaign))
        delayed_receipt = self.receipt(delayed)
        first = self.acquire(self.propose(2, campaign))
        self.assertEqual(self.campaigns.settle(first, self.receipt(first), self.key)["disposition"], "PROMOTED")
        sign.write_text("-1")
        returning = self.acquire(self.propose(0, campaign))
        self.assertEqual(self.campaigns.settle(returning, self.receipt(returning), self.key)["disposition"], "PROMOTED")
        state = self.campaigns.status(campaign)
        self.assertEqual((state["incumbent"], state["sequence"]), (digest(self.initial), 2))
        self.assertEqual(self.campaigns.settle(delayed, delayed_receipt, self.key)["disposition"], "STALE_INCUMBENT")
        with self.assertRaisesRegex(RIError, "expected incumbent revision"):
            self.campaigns.propose(campaign, b'{"value":5}', "stale client", expected=digest(self.initial))

    def test_holdout_is_separate_single_access_and_never_public_feedback(self):
        with self.assertRaisesRegex(RIError, "already frozen"):
            self.make_campaign(data_purpose=DataPurpose.FINAL_HOLDOUT)
        with self.assertRaisesRegex(RIError, "seed is already frozen"):
            self.make_campaign(dataset=b"42", data_purpose=DataPurpose.FINAL_HOLDOUT)
        final = self.make_campaign(dataset=b"42", data_purpose=DataPurpose.FINAL_HOLDOUT,
                                   protocol=replace(self.protocol, seeds=(5, 6)))
        trial = self.propose(4, final)
        result = execute(self.campaigns, trial, "operator", self.key, digest(self.evaluator))
        self.assertEqual(result["disposition"], "EVALUATED_ONLY")
        with self.assertRaisesRegex(RIError, "PUBLIC campaign and non-holdout"):
            self.campaigns.research_feedback(trial, result["run"], self.key, public=True)
        with self.assertRaisesRegex(RIError, "holdout already attempted"):
            self.acquire(self.propose(5, final))

    def test_private_candidate_stays_private_after_promotion(self):
        evaluator = self.evaluator + b"# unique public scope\n"
        public = self.make_campaign(evaluator=evaluator, dataset=b"77", initial=b'{"value":77}',
                                    sensitivity=Sensitivity.PUBLIC)
        key = self.campaigns.status(public)["incumbent"]
        trial = self.campaigns.propose(public, b'{"value":81}', "private input", expected=key,
                                      expected_revision=0, sensitivity=Sensitivity.PRIVATE)
        result = execute(self.campaigns, trial, "operator", self.key, digest(evaluator))
        self.assertEqual(result["disposition"], "PROMOTED")
        with self.assertRaisesRegex(RIError, "PUBLIC campaign"):
            self.campaigns.public_brief(public)

    def test_recovery_rebuilds_authenticated_full_sample_journal(self):
        trial = self.propose(4)
        script = """
import os, sys
from pathlib import Path
from ri.campaign import Campaigns
from ri.ledger import Ledger
from ri import campaign_runner
saver = campaign_runner._persist
def kill_before_final(path, content):
    if path.parent.name == 'receipts':
        os._exit(29)
    saver(path, content)
campaign_runner._persist = kill_before_final
campaign_runner.execute(Campaigns(Ledger(Path(sys.argv[1]), lambda: 1000)), sys.argv[2],
                        'crashed operator', bytes(range(32)), sys.argv[3])
"""
        result = subprocess.run([sys.executable, "-c", script, str(self.ledger.path), trial, digest(self.evaluator)],
                                check=False, timeout=15)
        self.assertEqual(result.returncode, 29)
        run = self.campaigns.status(self.campaign)["history"][0]["run"]
        self.assertEqual(recover(self.campaigns, run, self.key)["disposition"], "PROMOTED")
        self.assertIn("last_sample_observed_at", self.campaigns.evidence(trial, run, self.key)["timing"])

    def test_lease_replay_and_compare_and_swap(self):
        left, right = self.propose(2), self.propose(3)
        a, b = self.acquire(left), self.acquire(right)
        raw = self.receipt(a)
        with self.assertRaisesRegex(RIError, "does not bind"):
            self.campaigns.settle(b, raw, self.key)
        self.assertEqual(self.campaigns.settle(a, raw, self.key)["disposition"], "PROMOTED")
        self.assertEqual(self.campaigns.settle(b, self.receipt(b), self.key)["disposition"], "STALE_INCUMBENT")
        self.now += 10
        self.assertEqual(self.campaigns.settle(a, raw, self.key)["disposition"], "PROMOTED")
        self.assertEqual(self.campaigns.status(self.campaign)["sequence"], 1)

    def test_same_trial_replayed_receipt_rejected_after_expiry(self):
        trial = self.propose(4)
        expired = self.acquire(trial)
        raw = self.receipt(expired)
        self.now += 8
        replacement = self.acquire(trial)
        with self.assertRaisesRegex(RIError, "does not bind"):
            self.campaigns.settle(replacement, raw, self.key)
        late = self.campaigns.settle(expired, raw, self.key)
        self.assertEqual(late["disposition"], "LATE_EVIDENCE_ONLY")
        self.assertEqual(self.campaigns.status(self.campaign)["sequence"], 0)
        self.assertEqual(self.campaigns.status(self.campaign)["history"][0]["disposition"], "EXPIRED")

    def test_operator_execution_journal_and_reproduction(self):
        trial = self.propose(4)
        original = execute(self.campaigns, trial, "operator", self.key, digest(self.evaluator))
        self.assertEqual(recover(self.campaigns, original["run"], self.key), original)
        checked = self.campaigns.evidence(trial, original["run"], self.key)
        self.assertEqual(checked["decision"], "PROMOTE")
        self.assertNotIn("observation", checked)
        replay = execute(self.campaigns, trial, "reproducer", self.key, digest(self.evaluator),
                         reproduce=original["run"])
        self.assertEqual(replay["disposition"], "REPRODUCED")
        self.assertNotEqual(replay["run"], original["run"])
        self.assertEqual(self.campaigns.status(self.campaign)["sequence"], 1)

    def test_closed_campaign_records_but_cannot_promote_active_work(self):
        trial = self.propose(4)
        lease = self.acquire(trial)
        self.campaigns.stop(self.campaign, self.key, "operator stop")
        self.assertEqual(self.campaigns.settle(lease, self.receipt(lease), self.key)["disposition"],
                         "CAMPAIGN_CLOSED")
        self.assertEqual(self.campaigns.status(self.campaign)["sequence"], 0)

    def test_no_run_when_frozen_window_would_cross_deadline(self):
        campaign = self.make_campaign(deadline=self.now + 3)
        trial = self.propose(2, campaign)
        self.now += 2
        with self.assertRaisesRegex(RIError, "would exceed"):
            self.acquire(trial)

    def test_search_rejects_runner_and_environment_drift(self):
        trial = self.propose(3)
        with self.assertRaisesRegex(RIError, "runner implementation"):
            self.campaigns.acquire(trial, "drifted", {**self.execution, "contract": "new code"}, self.key)
        with self.assertRaisesRegex(RIError, "search environment"):
            self.campaigns.acquire(trial, "drifted", {**self.execution, "environment": "new host"}, self.key)

    def test_external_briefs_only_contain_public_candidate_inputs(self):
        for privacy in (Sensitivity.PRIVATE, Sensitivity.RESTRICTED, Sensitivity.SECRET):
            with self.subTest(privacy=privacy):
                with self.assertRaisesRegex(RIError, "PUBLIC campaign"):
                    self.campaigns.public_brief(self.make_campaign(sensitivity=privacy))
        brief = self.campaigns.public_brief(self.make_campaign(sensitivity=Sensitivity.PUBLIC,
            evaluator=self.evaluator + b"# public fixture\n", dataset=b"100", initial=b'{"value":100}'))
        self.assertEqual(set(brief), {"campaign", "candidate_configuration", "incumbent", "incumbent_revision",
                                      "frozen_protocol"})
        self.assertEqual(brief["candidate_configuration"], {"value": 100})

    def test_supervisor_exit_after_receipt_journal_can_be_recovered(self):
        trial = self.propose(4)
        program = """
import os, sys
from pathlib import Path
from ri.campaign import Campaigns
from ri.ledger import Ledger
from ri import campaign_runner
campaign_runner.recover = lambda *args: os._exit(28)
campaign_runner.execute(Campaigns(Ledger(Path(sys.argv[1]), lambda: 1000)), sys.argv[2],
                        'crashed operator', bytes(range(32)), sys.argv[3])
"""
        child = subprocess.run([sys.executable, "-c", program, str(self.ledger.path), trial, digest(self.evaluator)],
                               check=False, timeout=15)
        self.assertEqual(child.returncode, 28)
        report = self.campaigns.status(self.campaign)
        self.assertEqual(report["sequence"], 0)
        run = report["history"][0]["run"]
        self.assertEqual(recover(self.campaigns, run, self.key)["disposition"], "PROMOTED")
        self.assertEqual(self.campaigns.status(self.campaign)["sequence"], 1)

    def test_output_limit_bounds_noisy_evaluator_per_seed_logs(self):
        evaluator = b"def score(config, dataset, seed):\n    print('x' * 2_000_000)\n    return 0\n"
        campaign = self.make_campaign(evaluator=evaluator)
        trial = self.propose(2, campaign)
        report = execute(self.campaigns, trial, "noisy", self.key, digest(evaluator))
        self.assertEqual(report["decision"], "INVALID")
        self.assertEqual(report["disposition"], "INVALID")
        journal = from_json((self.folder / "receipts" / (report["run"] + ".json")).read_bytes())
        payload = from_json(from_json(journal["receipt"])["payload"])
        self.assertEqual(payload["observation"]["outcome"], "output_limit")
        self.assertTrue(payload["observation"]["arms"]["candidate"]["runs"][0]["streams"]["stdout"]["truncated"])
        self.assertLess(len(journal["receipt"]), 20_000)

    @unittest.skipUnless(sys.platform == "win32", "Windows Job Objects only")
    def test_evaluator_cannot_launch_a_second_active_process_on_windows(self):
        evaluator = b"""import subprocess, sys
def score(config, dataset, seed):
    try:
        child = subprocess.run([sys.executable, '-c', 'print(999)'], capture_output=True, timeout=1)
    except OSError:
        return config['value']
    if child.returncode:
        return config['value']
    raise RuntimeError('Windows Job Object allowed a child process')
"""
        campaign = self.make_campaign(evaluator=evaluator)
        result = execute(self.campaigns, self.propose(2, campaign), "windows-harness", self.key, digest(evaluator))
        self.assertEqual(result["disposition"], "PROMOTED")


if __name__ == "__main__":
    unittest.main()
