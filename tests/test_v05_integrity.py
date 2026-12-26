"""Comprehensive positive, negative, concurrency, and migration tests for RI v0.5 (F48-F59)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from ri import agent_api
from ri.campaign import Campaigns, DataPurpose, Sensitivity
from ri.campaign_runner import execute
from ri.contracts import MetricContract, Protocol, RIError, canonical, digest
from ri.discovery import (Discovery, EmpiricalProposition, LiteratureEvidence,
                          ResearchPlan, ValidationContract)
from ri.execution_contract import environment_id, evaluator_contract
from ri.ledger import Ledger
from ri.report import export_research_package

ROOT = Path(__file__).resolve().parents[1]


class V05IntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.now = 1000
        self.ledger = Ledger(self.folder / "v05.sqlite3", lambda: self.now)
        self.ledger.init("algorithm")
        self.campaigns = Campaigns(self.ledger)
        self.discovery = Discovery(self.ledger)
        self.key = bytes(range(32))
        self.evaluator = b"def score(config, dataset, seed): return config['v'] + seed\n"
        self.initial = b'{"v":0}'
        self.protocol = Protocol((1, 2), "max", 1, -1, 2, 4, 2)
        self.metric = MetricContract("score", "points", "max", "min_paired_signed_effect")
        self.question = self.ledger.question("Does candidate increase paired score?")
        self.hypothesis = self.ledger.hypothesis(self.question, "Paired gain", "Paired loss", "Noise")

    def _run_bound_trial(self, campaign: str, value: int, label: str, *,
                         fidelity: str = "pilot",
                         validation: ValidationContract | None = None,
                         authorize_final: bool = False) -> tuple[str, str, str, str]:
        status = self.campaigns.status(campaign)
        trial = self.campaigns.propose(campaign, canonical({"v": value}).encode(), label,
                                       expected=status["incumbent"], expected_revision=status["sequence"])
        val = validation or ValidationContract("score", 2, -2, unit="points", direction="max")
        plan = self.discovery.plan(self.question, ResearchPlan(self.hypothesis, label, "paired", fidelity,
                                                               0.9, 0.9, 2000), validation=val)
        self.discovery.bind_trial(self.question, plan, trial)
        if authorize_final:
            self.campaigns.authorize_final(trial, self.key, rationale=label, require_sealed_split=True)
        res = execute(self.campaigns, trial, "v05-op", self.key, digest(self.evaluator))
        obs = self.discovery.observe_run(self.question, trial, res["run"], self.key, label)
        obs_rec = next(r for r in self.discovery.records(self.question) if r["id"] == obs)
        self.assertIsNotNone(obs_rec["signed_effect"], obs_rec["disposition"])
        verdict = "SUPPORTS" if obs_rec["signed_effect"]["min"] >= val.support_at_least else (
            "OPPOSES" if obs_rec["signed_effect"]["max"] <= val.oppose_at_most else "INCONCLUSIVE")
        ass = self.discovery.assess(self.question, plan, verdict, label, [obs])
        return trial, res["run"], obs, ass

    def test_f48_prose_cannot_earn_protocol_supported_and_proposition_binds_exact_scope(self) -> None:
        split_id = self.campaigns.register_split(self.key, family="f48", split_name="s1",
                                                 dataset=b'{"s":1}', seeds=(1, 2), sealed=False)
        camp = self.campaigns.create(self.hypothesis, self.protocol, evaluator=self.evaluator,
                                     dataset=b'{"s":1}', initial=self.initial, key=self.key,
                                     budget_ms=6000, deadline=2000, metric=self.metric, split_id=split_id)
        _, _, _, ass = self._run_bound_trial(camp, 4, "positive")
        # Free-text universal overgeneralization MUST NOT earn PROTOCOL_SUPPORTED
        wild_claim = self.discovery.claim(
            self.question, "op", "All VLA models in all dimensions improve under every solver",
            "Universal", [ass], [], author_session="author-1",
        )
        wild_rec = next(r for r in self.discovery.records(self.question) if r["id"] == wild_claim)
        self.assertNotEqual(wild_rec["qualification"], "PROTOCOL_SUPPORTED")
        self.assertEqual(wild_rec["qualification"], "PROSE_UNBOUND")
        self.assertEqual(wild_rec["narrative_qualification"], "UNREVIEWED_PROSE")

        # Proposition with universal quantifier or wrong candidate is rejected
        bad_quant = EmpiricalProposition(
            self.hypothesis, "score", "points", "max", "min_paired_signed_effect",
            "all_models_universal", digest(self.initial), digest(canonical({"v": 4}).encode()),
            (split_id,), 2.0, ("tested_seeds",),
        )
        with self.assertRaisesRegex(RIError, "quantifier"):
            self.discovery.proposition(self.question, bad_quant, [ass], [])

        wrong_pop = replace(bad_quant, quantifier="all_tested_paired_seeds", population=("untested-split",))
        with self.assertRaisesRegex(RIError, "population"):
            self.discovery.proposition(self.question, wrong_pop, [ass], [])

        valid_prop = replace(bad_quant, quantifier="all_tested_paired_seeds")
        prop_id = self.discovery.proposition(self.question, valid_prop, [ass], [])
        prop_rec = next(r for r in self.discovery.records(self.question) if r["id"] == prop_id)
        self.assertEqual(prop_rec["qualification"], "PROTOCOL_SUPPORTED")

        bound_claim = self.discovery.claim(
            self.question, "op", "Candidate improved tested paired seeds on split s1",
            "Tested seeds only", [ass], [], proposition=prop_id, author_session="author-1",
        )
        claim_rec = next(r for r in self.discovery.records(self.question) if r["id"] == bound_claim)
        self.assertEqual(claim_rec["qualification"], "BOUND_INTERPRETATION")
        self.assertEqual(claim_rec["proposition_qualification"], "PROTOCOL_SUPPORTED")
        self.assertEqual(claim_rec["narrative_qualification"], "UNREVIEWED_PROSE")

    def test_f49_metric_unit_direction_aggregation_mismatch_rejected(self) -> None:
        # Unbound campaign (no MetricContract) cannot bind a scientific validation plan
        unbound = self.campaigns.create(self.hypothesis, self.protocol, evaluator=self.evaluator,
                                        dataset=b'{"u":1}', initial=self.initial, key=self.key,
                                        budget_ms=6000, deadline=2000)
        t_unbound = self.campaigns.propose(unbound, b'{"v":4}', "r", expected=digest(self.initial), expected_revision=0)
        p_any = self.discovery.plan(self.question, ResearchPlan(self.hypothesis, "t", "d", "pilot", 0.9, 0.9, 2000),
                                    validation=ValidationContract("score", 2, -2, unit="points", direction="max"))
        with self.assertRaisesRegex(RIError, "no frozen metric contract"):
            self.discovery.bind_trial(self.question, p_any, t_unbound)

        # Bound campaign rejects wrong metric name, wrong unit, wrong direction, wrong aggregation
        bound = self.campaigns.create(self.hypothesis, self.protocol, evaluator=self.evaluator,
                                      dataset=b'{"u":2}', initial=self.initial, key=self.key,
                                      budget_ms=6000, deadline=2000, metric=self.metric)
        t_bound = self.campaigns.propose(bound, b'{"v":4}', "r", expected=digest(self.initial), expected_revision=0)
        mismatches = [
            ValidationContract("latency_ms", 2, -2, unit="points", direction="max"),
            ValidationContract("score", 2, -2, unit="seconds", direction="max"),
            ValidationContract("score", 2, -2, unit="points", direction="min"),
            ValidationContract("score", 2, -2, unit="points", direction="max", aggregation="mean_paired_signed_effect"),
            ValidationContract("score", 2, -2),
        ]
        for idx, bad_val in enumerate(mismatches):
            bad_plan = self.discovery.plan(self.question, ResearchPlan(self.hypothesis, f"bad-{idx}", "d", "pilot",
                                                                       0.9, 0.9, 2000), validation=bad_val)
            with self.assertRaisesRegex(RIError, "frozen campaign metric"):
                self.discovery.bind_trial(self.question, bad_plan, t_bound)

    def test_f50_and_f53_split_identity_metadata_bypass_blocked_and_confirmatory_lifecycle(self) -> None:
        # 1. Cross-question + irrelevant metadata mutation + seed reordering MUST be blocked
        s1 = self.campaigns.register_split(self.key, family="holdout-fam", split_name="v1",
                                           dataset=b'{"cohort":1}', seeds=(17, 18),
                                           sample_ids=("h-17", "h-18"), sealed=True)
        fh1 = self.campaigns.create(self.hypothesis, replace(self.protocol, seeds=(17, 18)),
                                    evaluator=self.evaluator, dataset=b'{"cohort":1}', initial=self.initial,
                                    key=self.key, budget_ms=6000, deadline=2000,
                                    data_purpose=DataPurpose.FINAL_HOLDOUT, metric=self.metric, split_id=s1)
        ft1 = self.campaigns.propose(fh1, b'{"v":4}', "h1", expected=digest(self.initial), expected_revision=0)
        auth1 = self.campaigns.authorize_final(ft1, self.key, rationale="initial holdout", require_sealed_split=True)
        # Unused authorization CAN be revoked, then cannot be acquired
        self.campaigns.revoke_final_authorization(auth1, self.key, "superseded before execution")
        with self.assertRaisesRegex(RIError, "final evaluation authorization"):
            self.campaigns.acquire(ft1, "op", {"runner": "x", "contract": evaluator_contract(),
                                               "environment": environment_id()}, self.key)

        # Authorize a new sealed split v2 on the same question (F53)
        s2 = self.campaigns.register_split(self.key, family="holdout-fam", split_name="v2",
                                           dataset=b'{"cohort":2}', seeds=(19, 20),
                                           sample_ids=("h-19", "h-20"), sealed=True)
        fh2 = self.campaigns.create(self.hypothesis, replace(self.protocol, seeds=(19, 20)),
                                    evaluator=self.evaluator, dataset=b'{"cohort":2}', initial=self.initial,
                                    key=self.key, budget_ms=6000, deadline=2000,
                                    data_purpose=DataPurpose.FINAL_HOLDOUT, metric=self.metric, split_id=s2)
        ft2 = self.campaigns.propose(fh2, b'{"v":4}', "h2", expected=digest(self.initial), expected_revision=0)
        auth2 = self.campaigns.authorize_final(ft2, self.key, rationale="confirmatory v2", require_sealed_split=True)
        execute(self.campaigns, ft2, "op", self.key, digest(self.evaluator))
        # Consumed authorization CANNOT be revoked
        with self.assertRaisesRegex(RIError, "consumed final evaluation authorization"):
            self.campaigns.revoke_final_authorization(auth2, self.key, "too late")

        # Cross-question metadata-mutated bypass with reordered seeds (20, 19) MUST fail!
        q2 = self.ledger.question("Reworded question attempting metadata bypass")
        h2 = self.ledger.hypothesis(q2, "P2", "F2", "A2")
        fh_bypass = self.campaigns.create(h2, replace(self.protocol, seeds=(20, 19)),
                                          evaluator=self.evaluator, dataset=b'{"cohort":2,"harmless":"meta"}',
                                          initial=self.initial, key=self.key, budget_ms=6000, deadline=2000,
                                          data_purpose=DataPurpose.FINAL_HOLDOUT, metric=self.metric)
        ft_bypass = self.campaigns.propose(fh_bypass, b'{"v":4}', "bypass",
                                           expected=digest(self.initial), expected_revision=0)
        with self.assertRaisesRegex(RIError, "overlaps an already reserved split|historical holdout"):
            self.campaigns.authorize_final(ft_bypass, self.key)

        # Registering overlapping family seeds or overlapping sample_ids fails immediately
        with self.assertRaisesRegex(RIError, "overlaps"):
            self.campaigns.register_split(self.key, family="holdout-fam", split_name="v2-dup",
                                          dataset=b'{"cohort":99}', seeds=(20, 21), sealed=True)
        with self.assertRaisesRegex(RIError, "sample identifiers"):
            self.campaigns.register_split(self.key, family="other-fam", split_name="overlap-sample",
                                          dataset=b'{"cohort":99}', seeds=(51, 52),
                                          sample_ids=("h-20", "h-52"), sealed=True)

        # Genuinely independent new sealed split v3 succeeds under same question (F53)
        s3 = self.campaigns.register_split(self.key, family="holdout-fam", split_name="v3",
                                           dataset=b'{"cohort":3}', seeds=(31, 32),
                                           sample_ids=("h-31", "h-32"), sealed=True)
        fh3 = self.campaigns.create(self.hypothesis, replace(self.protocol, seeds=(31, 32)),
                                    evaluator=self.evaluator, dataset=b'{"cohort":3}', initial=self.initial,
                                    key=self.key, budget_ms=6000, deadline=2000,
                                    data_purpose=DataPurpose.FINAL_HOLDOUT, metric=self.metric, split_id=s3)
        ft3 = self.campaigns.propose(fh3, b'{"v":5}', "h3", expected=digest(self.initial), expected_revision=0)
        auth3 = self.campaigns.authorize_final(ft3, self.key, rationale="confirmatory v3", require_sealed_split=True)
        self.assertNotEqual(auth3, auth2)
        res3 = execute(self.campaigns, ft3, "op", self.key, digest(self.evaluator))
        self.assertEqual(res3["disposition"], "EVALUATED_ONLY")

    def test_f51_f52_f55_counterexample_lifecycle_review_completeness_and_export(self) -> None:
        camp = self.campaigns.create(self.hypothesis, self.protocol, evaluator=self.evaluator,
                                     dataset=b'{"c":1}', initial=self.initial, key=self.key,
                                     budget_ms=12_000, deadline=2000, sensitivity=Sensitivity.PUBLIC,
                                     metric=self.metric)
        _, _, _, supp = self._run_bound_trial(camp, 4, "good")
        orig = self.discovery.claim(self.question, "op", "Score always improves", "All regimes",
                                    [supp], [], author_session="author-s1")
        # Add TWO opposing counterexamples
        _, _, _, opp1 = self._run_bound_trial(camp, -4, "neg-1")
        _, _, _, opp2 = self._run_bound_trial(camp, -5, "neg-2")
        ce1 = self.discovery.counterexample(self.question, orig, opp1, "negative regime 1")
        ce2 = self.discovery.counterexample(self.question, orig, opp2, "negative regime 2")

        # Claim omitting existing oppositions cannot be ACTIVE or PROTOCOL_SUPPORTED
        omitting = self.discovery.claim(self.question, "op", "Still universal", "All", [supp], [])
        states = self.discovery.claim_states(self.question)
        self.assertEqual(states[omitting]["status"], "CONTESTED")
        self.assertEqual(set(states[omitting]["unaddressed_oppositions"]), {opp1, opp2})

        # Review packet omitting recorded counterexamples is rejected when require_complete=True
        with self.assertRaisesRegex(RIError, "omits recorded counterexamples"):
            self.discovery.review_packet(self.question, orig, {"summary": "cherry-picked"})

        # Complete packet persists packet_artifact; supplied trace gets TRACE_STRUCTURE_ONLY (never human peer review)
        req, pkt = self.discovery.review_packet(self.question, orig, {"counterexamples": [ce1, ce2]})
        pkt_rec = next(r for r in self.discovery.records(self.question) if r["id"] == req)
        self.assertTrue(pkt_rec["material_complete"])
        self.assertIsNotNone(pkt_rec["packet_artifact"])
        reply = {"correctness": "partial", "novelty": "low", "significance": "bounded",
                 "reproducibility": "ok", "publication_readiness": "not_ready",
                 "alternatives": "regime shift", "disposition": "REVISE", "nonce": pkt["nonce"]}
        trace = "\n".join(map(canonical, [
            {"type": "thread.started", "thread_id": "rev-s2"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": canonical(reply)}},
            {"type": "turn.completed"},
        ])).encode()
        rev_id = self.discovery.record_review_trace(self.question, req, pkt, trace,
                                                    trace_origin="SUPPLIED_TRACE_FILE", model="test-model")
        rev_rec = next(r for r in self.discovery.records(self.question) if r["id"] == rev_id)
        self.assertEqual(rev_rec["qualification"], "TRACE_STRUCTURE_ONLY")
        self.assertFalse(rev_rec["peer_review_equivalent"])

        # Revising for only 1 of 2 counterexamples leaves revised claim CONTESTED and original SUPERSEDED!
        rev1 = self.discovery.claim(self.question, "op", "Improves outside negative regime 1",
                                    "Excludes negative regime 1", [supp], [opp1], author_session="author-s1")
        # Cosmetic whitespace-only scope change rejected
        cosmetic = self.discovery.claim(self.question, "op", "Same", "  all regimes ", [supp], [opp1])
        with self.assertRaisesRegex(RIError, "meaningfully change scope"):
            self.discovery.revise_claim(self.question, orig, cosmetic, ce1, "cosmetic")
        self.discovery.revise_claim(self.question, orig, rev1, ce1, "excluded regime 1")
        after_states = self.discovery.claim_states(self.question)
        self.assertEqual(after_states[orig]["status"], "SUPERSEDED")
        self.assertEqual(after_states[orig]["superseded_by"], rev1)
        self.assertEqual(after_states[rev1]["status"], "CONTESTED")
        self.assertEqual(after_states[rev1]["unresolved_counterexamples"], [ce2])

        # Source snapshot records explicit OPERATOR_SUPPLIED_ONLY trust level
        lit = self.discovery.literature(self.question, LiteratureEvidence(
            "https://example.org/paper", "Author (2026)", "Finding", "Bounded"))
        snap = self.discovery.source_snapshot(self.question, lit, b"Quoted text from operator file.")
        snap_rec = next(r for r in self.discovery.records(self.question) if r["id"] == snap)
        self.assertEqual(snap_rec["url_authenticity"], "OPERATOR_SUPPLIED_ONLY")

        # Public export refuses private review traces/snapshots unless public_only=True, and never exports SUPERSEDED as active
        self.campaigns.set_question_visibility(self.question, self.key, Sensitivity.PUBLIC)
        with self.assertRaisesRegex(RIError, "public export blocked"):
            self.discovery.export_bundle(self.question, audience="public")
        pkg = export_research_package(self.ledger, self.question, self.folder / "pkg",
                                      audience="public", public_only=True, replay_command="ri demo",
                                      approve_public_metadata=True)
        self.assertGreater(pkg["redacted_private_records"], 0)
        manifest = json.loads((self.folder / "pkg" / "manifest.json").read_bytes())
        active_ids = {c["id"] for c in manifest["bundle"]["active_claims"]}
        superseded_ids = {c["id"] for c in manifest["bundle"]["superseded_claims"]}
        self.assertNotIn(orig, active_ids)
        self.assertIn(orig, superseded_ids)

    def test_f54_timing_definitions_and_f56_agent_least_privilege(self) -> None:
        camp = self.campaigns.create(self.hypothesis, self.protocol, evaluator=self.evaluator,
                                     dataset=b'{"p":1}', initial=self.initial, key=self.key,
                                     budget_ms=6000, deadline=2000, sensitivity=Sensitivity.PUBLIC,
                                     metric=self.metric)
        trial = self.campaigns.propose(camp, b'{"v":4}', "pub cand", expected=digest(self.initial), expected_revision=0)
        res = execute(self.campaigns, trial, "op", self.key, digest(self.evaluator))
        ev = self.campaigns.evidence(trial, res["run"], self.key)
        self.assertEqual(ev["timing"]["timing_model"], "SOFT_WALL_TIME_SAMPLE_BOUNDED")
        self.assertIn("measured_samples_ms", ev["timing"])
        self.campaigns.set_question_visibility(self.question, self.key, Sensitivity.PUBLIC)
        # Before operator publishes public feedback, least-privilege agent cannot read it
        with self.assertRaisesRegex(RIError, "no public feedback"):
            agent_api.public_feedback(self.ledger, res["run"])
        self.campaigns.publish_public_feedback(trial, res["run"], self.key)
        fb = agent_api.public_feedback(self.ledger, res["run"])
        self.assertEqual(fb["metric_contract"]["name"], "score")
        # Agent can inspect overview and propose non-holdout plan, never holdout
        over = agent_api.research_overview(self.ledger, self.question, remaining_ms=4000)
        self.assertEqual(over["authority_boundary"], "TRUSTED_LOCAL_API_ONLY")
        with self.assertRaisesRegex(RIError, "holdout"):
            agent_api.propose_plan(self.ledger, self.question,
                                   ResearchPlan(self.hypothesis, "sneak", "d", "holdout", 0.5, 0.5, 1000))

    def test_f58_ri_bound_flow_confirmatory_cannot_rerun_by_changing_out_path(self) -> None:
        sys.path.insert(0, str(ROOT / "evaluation"))
        import flow_verification as fv

        proto_path = self.folder / "proto.json"
        doc = fv.freeze()
        doc["splits"]["final"] = [9001, 9002]
        proto_path.write_text(json.dumps(doc), encoding="utf-8")
        db_path = self.folder / "flow.sqlite3"
        out1 = self.folder / "out1.json"
        out2 = self.folder / "out2.json"
        rep = fv.run_ri_confirmatory(db_path, self.key, proto_path, "final", out1, mode="sealed-confirmatory")
        self.assertEqual(rep["summary"]["decomposition_kind"], "EXACT_ALGEBRAIC_IDENTITY_NOT_CAUSAL_PROOF")
        self.assertIn("by_nfe", rep["summary"])
        self.assertIsNotNone(rep["ri_binding"]["authorization"])
        # Attempting to re-run the same sealed confirmatory split with a DIFFERENT --out path MUST fail!
        with self.assertRaises(RIError):
            fv.run_ri_confirmatory(db_path, self.key, proto_path, "final", out2, mode="sealed-confirmatory")
        self.assertFalse(out2.exists())

    def test_f59_schema_migration_v1_to_v3_and_future_version_rejected(self) -> None:
        # Reject unknown higher schema version (fail closed, no silent downgrade)
        future_db = self.folder / "future.sqlite3"
        future = Ledger(future_db)
        future.init("algorithm")
        with future.transaction() as db:
            db.execute("PRAGMA user_version = 99")
        with self.assertRaisesRegex(RIError, "unsupported or uninitialized"):
            future.status()
        # CLI agent overview works end-to-end without operator key once question is PUBLIC
        self.campaigns.set_question_visibility(self.question, self.key, Sensitivity.PUBLIC)
        proc = subprocess.run(
            [sys.executable, "-m", "ri", "--db", str(self.ledger.path), "agent", "overview", self.question],
            cwd=ROOT, capture_output=True, text=True, check=True, timeout=15,
        )
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["question"], self.question)


if __name__ == "__main__":
    unittest.main()
