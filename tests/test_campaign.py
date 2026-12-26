import tempfile
import threading
import unittest
import subprocess
import sys
import random
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from ri.campaign import Campaigns, DataPurpose, Sensitivity
from ri.campaign_runner import execute, recover
from ri.contracts import MetricContract, Protocol, RIError, canonical, digest, from_json
from ri.discovery import Discovery, ResearchPlan, ValidationContract
from ri.execution_contract import environment_id, evaluator_contract
from ri.ledger import Ledger
from ri.receipts import ExecutionReceipt
from ri.runner import measure_campaign


class CampaignTests(unittest.TestCase):
    def test_private_source_snapshot_closes_public_export_for_identical_asset(self):
        from ri.discovery import LiteratureEvidence

        source_bytes = b'{"value":42}'
        with self.ledger.transaction(write=False) as db:
            q_id = db.execute("SELECT question FROM hypotheses WHERE id=?", (self.hypothesis,)).fetchone()[0]
        self.campaigns.set_question_visibility(q_id, self.key, Sensitivity.PUBLIC)
        campaign = self.make_campaign(sensitivity=Sensitivity.PUBLIC, evaluator=self.evaluator + b"# distinct fixture\n",
                                      dataset=b"42", initial=source_bytes)
        self.assertEqual(self.campaigns.public_brief(campaign)["candidate_configuration"], {"value": 42})
        question = self.ledger.question("Could a local source also contain protected content?")
        discovery = Discovery(self.ledger)
        source = discovery.literature(question, LiteratureEvidence("https://example.org/source", "Source",
                                                                     "Claim", "Local annotation"))
        snapshot = discovery.source_snapshot(question, source, source_bytes)
        checked = discovery.compare_source(question, snapshot, "42", "p. 1", "Bound comparison")
        with self.assertRaisesRegex(RIError, "PUBLIC campaign"):
            self.campaigns.public_brief(campaign)
        # Classification added after the comparison must follow the complete graph.
        with self.ledger.transaction() as db:
            self.campaigns._classify(db, digest(source_bytes), 2)
            self.assertEqual(self.campaigns._artifact_rank(db, checked), 2)

    def test_research_workflow_ranks_bound_plans_and_resumes_same_run(self):
        from ri import campaign_runner

        with self.ledger.transaction(write=False) as db:
            question = db.execute("SELECT question FROM hypotheses WHERE id=?", (self.hypothesis,)).fetchone()[0]
        alternative = self.ledger.hypothesis(question, "Alternative score mechanism", "Decline", "Other mechanism")
        alternative_campaign = self.campaigns.create(
            alternative, self.protocol, evaluator=self.evaluator, dataset=b"0", initial=self.initial,
            budget_ms=4000, deadline=2000, key=self.key,
            metric=MetricContract("score", "points", self.protocol.direction))
        study = Discovery(self.ledger)

        def plan(hypothesis, label, information):
            return study.plan(question, ResearchPlan(hypothesis, label, "Paired score margin", "pilot",
                                                     information, .9, 2000),
                              validation=ValidationContract("score", 2, -2, unit="points", direction="max"))

        first = plan(self.hypothesis, "Probe the leading intervention", .9)
        second = plan(alternative, "Probe the rival mechanism", .6)
        trial = self.propose(4)
        rival = self.propose(-4, alternative_campaign)
        study.bind_trial(question, first, trial)
        study.bind_trial(question, second, rival)
        self.assertIsNone(study.next_plan(question, 1999, bound=True))
        self.assertEqual(study.next_plan(question, 2000, bound=True)["id"], first)

        class Interrupted(RuntimeError):
            pass

        with patch.object(campaign_runner, "_finalize_samples", side_effect=Interrupted):
            with self.assertRaises(Interrupted):
                study.advance(question, first, "operator", self.key, digest(self.evaluator))
        run = self.campaigns.status(self.campaign)["history"][0]["run"]
        reopened = Discovery(self.ledger)
        result = reopened.advance(question, first, "operator", self.key, digest(self.evaluator))
        self.assertEqual(result["run"], run)
        self.assertEqual(result["scientific_verdict"], "SUPPORTS")
        self.assertEqual(len(self.campaigns.status(self.campaign)["history"]), 1)
        reopened.assess(question, first, "SUPPORTS", "The preregistered margin passed", [result["observation"]])
        self.assertEqual(reopened.next_plan(question, 2000, bound=True)["id"], second)

        result = reopened.advance(question, second, "operator", self.key, digest(self.evaluator))
        opposing = reopened.assess(question, second, "OPPOSES", "The candidate reduced the paired score",
                                  [result["observation"]])
        disproven = plan(alternative, "Repeat the contradicted intervention", .8)
        disproven_trial = self.propose(-3, alternative_campaign)
        reopened.bind_trial(question, disproven, disproven_trial)
        reopened.retire_plan(question, disproven, opposing, "Qualified counterevidence")
        self.assertIsNone(reopened.next_plan(question, 2000, bound=True))
        with self.assertRaisesRegex(RIError, "retired"):
            self.acquire(disproven_trial)
        follow_up = plan(self.hypothesis, "Test a larger effect after observing the control", .7)
        self.assertEqual(reopened.next_plan(question, 2000)["id"], follow_up)

    def test_research_workflow_preserves_partial_run_and_fences_replacement(self):
        with self.ledger.transaction(write=False) as db:
            question = db.execute("SELECT question FROM hypotheses WHERE id=?", (self.hypothesis,)).fetchone()[0]
        study = Discovery(self.ledger)
        trial = self.propose(4)
        plan = study.plan(question, ResearchPlan(self.hypothesis, "Test dose", "Score", "pilot", .9, .9, 2000),
                          validation=ValidationContract("score", 2, -2, unit="points", direction="max"))
        study.bind_trial(question, plan, trial)
        original = self.acquire(trial)
        digest_value = digest(self.evaluator)
        waiting = study.advance(question, plan, "operator", self.key, digest_value, retry_expired=True)
        self.assertEqual((waiting["state"], waiting["run"]), ("RUNNING", original.run))
        self.now += 8
        pending = study.advance(question, plan, "operator", self.key, digest_value)
        self.assertEqual((pending["state"], pending["run"]), ("RECOVERY_REQUIRED", original.run))
        replacement = study.advance(question, plan, "operator", self.key, digest_value, retry_expired=True)
        self.assertNotEqual(replacement["run"], original.run)
        self.assertEqual(replacement["scientific_verdict"], "SUPPORTS")
        self.assertEqual([item["disposition"] for item in self.campaigns.status(self.campaign)["history"]],
                         ["EXPIRED", "PROMOTED"])

    def test_research_workflow_uses_committed_receipt_without_local_journal(self):
        with self.ledger.transaction(write=False) as db:
            question = db.execute("SELECT question FROM hypotheses WHERE id=?", (self.hypothesis,)).fetchone()[0]
        study = Discovery(self.ledger)
        trial = self.propose(4)
        plan = study.plan(question, ResearchPlan(self.hypothesis, "Check ledger recovery", "Score", "pilot", .9, .9,
                                                 2000),
                          validation=ValidationContract("score", 2, -2, unit="points", direction="max"))
        study.bind_trial(question, plan, trial)
        lease = self.acquire(trial)
        self.campaigns.settle(lease, self.receipt(lease), self.key)
        self.assertFalse((self.folder / "receipts").exists())
        result = study.advance(question, plan, "operator", self.key, digest(self.evaluator))
        self.assertEqual((result["run"], result["scientific_verdict"]), (lease.run, "SUPPORTS"))

    def test_stale_recovery_cannot_spend_an_attempt_on_a_newer_expired_run(self):
        from ri import campaign_runner

        with self.ledger.transaction(write=False) as db:
            question = db.execute("SELECT question FROM hypotheses WHERE id=?", (self.hypothesis,)).fetchone()[0]
        campaign = self.make_campaign(protocol=replace(self.protocol, attempts=3, budget_seconds=6))
        study = Discovery(self.ledger)
        trial = self.propose(4, campaign)
        plan = study.plan(question, ResearchPlan(self.hypothesis, "Fence repeated recovery", "Score", "pilot",
                                                 .9, .9, 2000),
                          validation=ValidationContract("score", 2, -2, unit="points", direction="max"))
        study.bind_trial(question, plan, trial)
        first = self.acquire(trial)
        self.now += 8
        original_recover = campaign_runner.recover
        replacements = []

        def recover_after_competitor(campaigns, run, key):
            result = original_recover(campaigns, run, key)
            if run == first.run and not replacements:
                replacements.append(self.acquire(trial))
                self.now += 8
            return result

        with patch.object(campaign_runner, "recover", side_effect=recover_after_competitor):
            result = study.advance(question, plan, "stale operator", self.key, digest(self.evaluator), retry_expired=True)
        self.assertEqual((result["run"], result["state"]), (replacements[0].run, "RECOVERY_REQUIRED"))
        self.assertEqual(len(self.campaigns.status(campaign)["history"]), 2)
        fresh = study.advance(question, plan, "fresh operator", self.key, digest(self.evaluator), retry_expired=True)
        self.assertNotEqual(fresh["run"], replacements[0].run)
        self.assertEqual(fresh["scientific_verdict"], "SUPPORTS")

    def test_late_receipt_remains_visible_without_closing_recoverable_plan(self):
        with self.ledger.transaction(write=False) as db:
            question = db.execute("SELECT question FROM hypotheses WHERE id=?", (self.hypothesis,)).fetchone()[0]
        study = Discovery(self.ledger)
        trial = self.propose(4)
        plan = study.plan(question, ResearchPlan(self.hypothesis, "Recover late evidence", "Score", "pilot", .9, .9,
                                                 2000),
                          validation=ValidationContract("score", 2, -2, unit="points", direction="max"))
        study.bind_trial(question, plan, trial)
        expired = self.acquire(trial)
        receipt = self.receipt(expired)
        self.now += 8
        self.assertEqual(self.campaigns.settle(expired, receipt, self.key)["disposition"], "LATE_EVIDENCE_ONLY")
        evidence = study.observe_run(question, trial, expired.run, self.key, "Retained late result")
        with self.assertRaisesRegex(RIError, "terminal search receipt"):
            study.assess(question, plan, "INVALID", "A late receipt should only be archived", [evidence])
        self.assertEqual(study.plan_states(question)[0]["state"], "RECOVERY_REQUIRED")
        archived = study.advance(question, plan, "operator", self.key, digest(self.evaluator))
        self.assertIn("observation", archived)
        self.assertNotIn("scientific_verdict", archived)
        result = study.advance(question, plan, "operator", self.key, digest(self.evaluator), retry_expired=True)
        self.assertEqual(result["scientific_verdict"], "SUPPORTS")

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
        metric = kwargs.pop("metric", MetricContract("score", "points", protocol.direction))
        config = {"key": self.key, "evaluator": self.evaluator, "dataset": b"0", "initial": self.initial,
                  "budget_ms": 6000, "deadline": 2000, "metric": metric, **kwargs}
        return self.campaigns.create(self.hypothesis, protocol, **config)

    def propose(self, value, campaign=None):
        campaign = self.campaign if campaign is None else campaign
        baseline = self.campaigns.status(campaign)["incumbent"]
        return self.campaigns.propose(campaign, canonical({"value": value}).encode(), "paired hypothesis",
                                      expected=baseline, expected_revision=self.campaigns.status(campaign)["sequence"])

    def acquire(self, trial):
        return self.campaigns.acquire(trial, "fixture", self.execution, self.key)

    def receipt(self, lease, source=None):
        inputs = self.campaigns.inputs(lease.trial)
        if source is None:
            source = from_json(measure_campaign(inputs.protocol, inputs.artifacts, self.folder / "scratch"))
        return ExecutionReceipt(inputs.campaign, lease.trial, lease.run, lease.generation, inputs.hashes,
                                self.execution, 50, source).seal(self.key)

    def test_forged_and_tampered_results_cannot_promote(self):
        trial = self.propose(4)
        lease = self.acquire(trial)
        with self.assertRaisesRegex(RIError, "receipt envelope"):
            self.campaigns.settle(lease, b'{"outcome":"ok","scores":[[1,0,100],[2,0,100]]}', self.key)
        receipt = self.receipt(lease)
        forged = from_json(receipt)
        altered = from_json(forged["payload"])["observation"]
        self.assertEqual(altered["outcome"], "ok")
        self.assertEqual(altered["scores"][0], [1, 1, 5])
        altered["scores"][0][2] += 1
        with self.assertRaisesRegex(RIError, "raw arms"):
            self.campaigns.settle(lease, self.receipt(lease, altered), self.key)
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
        self.campaigns.authorize_final(trial, self.key)
        result = execute(self.campaigns, trial, "operator", self.key, digest(self.evaluator))
        self.assertEqual(result["disposition"], "EVALUATED_ONLY")
        with self.assertRaisesRegex(RIError, "PUBLIC campaign and non-holdout"):
            self.campaigns.research_feedback(trial, result["run"], self.key, public=True)
        with self.assertRaisesRegex(RIError, "final evaluation authorization"):
            self.acquire(self.propose(5, final))

    def test_final_access_cannot_be_restored_by_reserializing_or_rebuilding(self):
        spec = replace(self.protocol, seeds=(7, 8))
        final = self.make_campaign(dataset=b'{"offset":1}', data_purpose=DataPurpose.FINAL_HOLDOUT,
                                   protocol=spec)
        trial = self.propose(4, final)
        with self.assertRaisesRegex(RIError, "final evaluation authorization"):
            self.acquire(trial)
        self.campaigns.authorize_final(trial, self.key)
        self.acquire(trial)
        rebuilt = self.make_campaign(dataset=b'{ "offset": 1 }', reason="renamed",
                                     protocol=replace(spec, budget_seconds=6),
                                     data_purpose=DataPurpose.FINAL_HOLDOUT)
        other = self.propose(5, rebuilt)
        with self.assertRaisesRegex(RIError, "final evaluation authorization"):
            self.campaigns.authorize_final(other, self.key)
        with self.assertRaisesRegex(RIError, "final evaluation authorization"):
            self.acquire(other)

    def test_final_holdout_blocks_partial_seed_reuse_across_questions_and_grants(self):
        dataset = b'{"cohort":1}'
        final = self.make_campaign(dataset=dataset, data_purpose=DataPurpose.FINAL_HOLDOUT,
                                   protocol=replace(self.protocol, seeds=(17, 18)))
        self.campaigns.authorize_final(self.propose(4, final), self.key)
        def new_trial(purpose, seeds):
            question = self.ledger.question(f"Reworded question using another grant for {purpose}")
            hypothesis = self.ledger.hypothesis(question, "Different summary", "Negative effect", "Sampling variation")
            new_grant = self.campaigns.authorize(self.key, budget_ms=6000, deadline=2000,
                                                 purpose=f"Separate grant for {purpose}")
            campaign = self.campaigns.create(hypothesis, replace(self.protocol, seeds=seeds), key=self.key,
                evaluator=self.evaluator, dataset=b'{ "cohort": 1 }', initial=self.initial, budget_ms=6000,
                deadline=2000, grant=new_grant, data_purpose=purpose)
            return self.propose(4, campaign)

        with self.assertRaisesRegex(RIError, "final evaluation authorization"):
            self.acquire(new_trial(DataPurpose.SEARCH, (18, 19)))
        with self.assertRaisesRegex(RIError, "final evaluation authorization"):
            self.campaigns.authorize_final(new_trial(DataPurpose.FINAL_HOLDOUT, (17, 20)), self.key)
        self.acquire(new_trial(DataPurpose.SEARCH, (21, 22)))

    def test_final_holdout_cannot_authorize_a_partly_exposed_validation_split(self):
        dataset = b'{"cohort":2}'
        searched = self.make_campaign(dataset=dataset, protocol=replace(self.protocol, seeds=(31, 32)))
        self.acquire(self.propose(4, searched))
        question = self.ledger.question("Could a new question inherit already exposed samples?")
        hypothesis = self.ledger.hypothesis(question, "A validation improvement", "A loss", "A selection effect")
        final = self.campaigns.create(hypothesis, replace(self.protocol, seeds=(32, 33)), key=self.key,
            evaluator=self.evaluator, dataset=b'{ "cohort": 2 }', initial=self.initial,
            budget_ms=6000, deadline=2000, data_purpose=DataPurpose.FINAL_HOLDOUT)
        with self.assertRaisesRegex(RIError, "final evaluation authorization"):
            self.campaigns.authorize_final(self.propose(4, final), self.key)

    def test_schema_migration_preserves_receipts_and_historical_holdout_spend(self):
        final = self.make_campaign(dataset=b"88", data_purpose=DataPurpose.FINAL_HOLDOUT,
                                   protocol=replace(self.protocol, seeds=(17, 18)))
        trial = self.propose(4, final)
        self.campaigns.authorize_final(trial, self.key)
        run = execute(self.campaigns, trial, "fixture", self.key, digest(self.evaluator))["run"]
        before = self.campaigns.evidence(trial, run, self.key)
        with self.ledger.transaction() as db:
            db.execute("DROP TABLE final_evaluation_access")
            db.execute("DROP TABLE final_evaluation_authorizations")
            db.execute("DROP TABLE artifact_dependencies")
            db.execute("PRAGMA user_version = 1")
        self.campaigns.initialize()
        self.assertEqual(before, self.campaigns.evidence(trial, run, self.key))
        with self.ledger.transaction(write=False) as db:
            self.assertEqual(5, db.execute("PRAGMA user_version").fetchone()[0])
        with self.assertRaisesRegex(RIError, "historical holdout"):
            self.campaigns.authorize_final(trial, self.key)

    def test_scientific_assessment_requires_preregistered_trial_and_effect(self):
        with self.ledger.transaction(write=False) as db:
            question = db.execute("SELECT question FROM hypotheses WHERE id=?", (self.hypothesis,)).fetchone()[0]
        discovery = Discovery(self.ledger)
        alternative = self.ledger.hypothesis(question, "Other prediction", "Other falsifier", "Other mechanism")
        def plan(hypothesis, task):
            return discovery.plan(question, ResearchPlan(hypothesis, task, "Paired effect", "pilot", .9, .8, 2000),
                                  validation=ValidationContract("score", 2, -2, unit="points", direction="max"))

        trial = self.propose(1)
        with self.assertRaisesRegex(RIError, "trial hypothesis does not match"):
            discovery.bind_trial(question, plan(alternative, "rival"), trial)
        contract = plan(self.hypothesis, "expected benefit")
        discovery.bind_trial(question, contract, trial)
        self.assertEqual(discovery.plan_states(question)[-1]["state"], "BOUND")
        reported = discovery.observe(question, "ORACLE_EVALUATED", "unverified", "Manual note")
        with self.assertRaisesRegex(RIError, "exact preregistered trial"):
            discovery.assess(question, contract, "INVALID", "Fabricated failure", [reported])
        lease = self.acquire(trial)
        self.assertEqual(discovery.plan_states(question)[-1]["state"], "RUNNING")
        self.campaigns.settle(lease, self.receipt(lease), self.key)
        self.assertEqual(discovery.plan_states(question)[-1]["state"], "AWAITING_ASSESSMENT")
        evidence = discovery.observe_run(question, trial, lease.run, self.key, "One point is below the threshold")
        with self.assertRaisesRegex(RIError, "yields INCONCLUSIVE"):
            discovery.assess(question, contract, "SUPPORTS", "Even a promotion is insufficient", [evidence])
        result = discovery.assess(question, contract, "INCONCLUSIVE", "Below threshold", [evidence])
        self.assertEqual(discovery.records(question)[-1]["qualification"], "PROTOCOL_VERIFIED")
        self.assertEqual(discovery.records(question)[-1]["id"], result)
        self.assertEqual(discovery.plan_states(question)[-1]["state"], "ASSESSED")
        second_trial = self.propose(3)
        other_lease = self.acquire(second_trial)
        self.campaigns.settle(other_lease, self.receipt(other_lease), self.key)
        other_evidence = discovery.observe_run(question, second_trial, other_lease.run, self.key, "Unrelated run")
        with self.assertRaisesRegex(RIError, "exact preregistered trial"):
            discovery.assess(question, contract, "SUPPORTS", "Same question is insufficient", [other_evidence])
        with self.assertRaisesRegex(RIError, "before execution"):
            discovery.bind_trial(question, plan(self.hypothesis, "post hoc"), second_trial)

    def test_counterexample_revises_scope_and_keeps_reproduction_links(self):
        with self.ledger.transaction(write=False) as db:
            question = db.execute("SELECT question FROM hypotheses WHERE id=?", (self.hypothesis,)).fetchone()[0]
        discovery = Discovery(self.ledger)

        def assess(label, value, verdict):
            plan = discovery.plan(question, ResearchPlan(self.hypothesis, label, "Paired effect", "pilot", .9, .8, 2000),
                                  validation=ValidationContract("score", 2, -2, unit="points", direction="max"))
            trial = self.propose(value)
            discovery.bind_trial(question, plan, trial)
            lease = self.acquire(trial)
            self.campaigns.settle(lease, self.receipt(lease), self.key)
            observation = discovery.observe_run(question, trial, lease.run, self.key, label)
            return discovery.assess(question, plan, verdict, label, [observation]), lease.run

        supporting, first_run = assess("initial improvement", 4, "SUPPORTS")
        original = discovery.claim(question, "operator", "Candidate improves score", "All values", [supporting], [])
        opposing, second_run = assess("failed counterexample", 1, "OPPOSES")
        counterexample = discovery.counterexample(question, original, opposing, "decreasing values")
        revised = discovery.claim(question, "operator", "Trials with larger values improved under the oracle",
                                  "Increasing values", [supporting], [opposing], assumptions=("Frozen oracle",),
                                  open_questions=("Other evaluators",))
        revision = discovery.revise_claim(question, original, revised, counterexample, "Narrowed after opposing receipt")
        records = {record["id"]: record for record in discovery.records(question)}
        self.assertEqual(records[revision]["original"], original)
        self.assertEqual({item["run"] for item in records[revised]["reproduction"]}, {first_run, second_run})
        with self.ledger.transaction() as db:
            db_receipt = db.execute("SELECT receipt FROM campaign_settlements WHERE run=?", (first_run,)).fetchone()[0]
            self.campaigns._classify(db, db_receipt, 3)
            self.assertEqual(self.campaigns._artifact_rank(db, revision), 3)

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

    def test_later_reclassification_reaches_derived_assets(self):
        setup = {"sensitivity": Sensitivity.PUBLIC, "dataset": b"41", "evaluator": self.evaluator + b"# chain\n"}
        first_campaign = self.make_campaign(**setup)
        first = self.propose(4, first_campaign)
        upstream = self.campaigns.store_candidate_response(self.acquire(first), self.key, b"42")
        self.assertEqual(upstream, digest(b"42"))
        second_campaign = self.make_campaign(**{**setup, "dataset": b"42"})
        second = self.propose(5, second_campaign)
        downstream = self.campaigns.store_candidate_response(self.acquire(second), self.key, b"43")
        with self.ledger.transaction() as db:
            self.campaigns._classify(db, digest(b"41"), 2)
            second_row = self.campaigns._get_campaign(db, second_campaign)
            self.assertEqual(self.campaigns._sensitivity(db, second_row, downstream), 2)
        with self.assertRaisesRegex(RIError, "PUBLIC campaign"):
            self.campaigns.public_brief(second_campaign)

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
        participants = threading.Barrier(4)

        def reconcile(_):
            participants.wait(timeout=5)
            return recover(self.campaigns, run, self.key)

        with ThreadPoolExecutor(max_workers=4) as pool:
            recovered = list(pool.map(reconcile, range(4)))
        self.assertEqual(recovered[0]["disposition"], "PROMOTED")
        self.assertTrue(all(result == recovered[0] for result in recovered))
        self.assertIn("last_sample_observed_at", self.campaigns.evidence(trial, run, self.key)["timing"])

    def test_normal_executor_and_recovery_publish_identical_receipt(self):
        from ri import campaign_runner

        trial = self.propose(4)
        original = campaign_runner._persist
        journal_ready, release = threading.Event(), threading.Event()

        def before_publish(path, content):
            if path.parent.name == "receipts" and threading.current_thread() is not threading.main_thread():
                journal_ready.set()
                self.assertTrue(release.wait(10))
            original(path, content)

        with patch.object(campaign_runner, "_persist", before_publish), ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(execute, self.campaigns, trial, "operator", self.key, digest(self.evaluator))
            try:
                self.assertTrue(journal_ready.wait(10))
                run = self.campaigns.status(self.campaign)["history"][0]["run"]
                recovered = recover(self.campaigns, run, self.key)
            finally:
                release.set()
            self.assertEqual(worker.result(timeout=10), recovered)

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
        with self.ledger.transaction(write=False) as db:
            q_id = db.execute("SELECT question FROM hypotheses WHERE id=?", (self.hypothesis,)).fetchone()[0]
        self.campaigns.set_question_visibility(q_id, self.key, Sensitivity.PUBLIC)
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
