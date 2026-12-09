"""Negative, concurrency, and boundary closure tests for RI v0.5.1 / v0.6 (F60-F69)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from ri import agent_api
from ri.campaign import Campaigns, DataPurpose, Sensitivity
from ri.campaign_runner import execute
from ri.contracts import MetricContract, Protocol, RIError, canonical, digest
from ri.discovery import (Discovery, EmpiricalProposition, ResearchPlan, ValidationContract)
from ri.ledger import Ledger
from ri.report import export_research_package, verify_research_package

ROOT = Path(__file__).resolve().parents[1]


class V051ClosureTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.now = 1000
        self.ledger = Ledger(self.folder / "v051.sqlite3", lambda: self.now)
        self.ledger.init("algorithm")
        self.campaigns = Campaigns(self.ledger)
        self.discovery = Discovery(self.ledger)
        self.key = bytes(range(32))
        self.pub_ev = b"def score(config, dataset, seed): return config['v'] + seed # pub\n"
        self.priv_ev = b"def score(config, dataset, seed): return config['v'] + seed # priv\n"
        self.metric = MetricContract("score", "pts", "max")

    def test_f60_private_and_holdout_canaries_never_leak_into_public_api_mcp_or_export(self) -> None:
        # Unclassified question defaults closed (cannot leak CANARY_UNCLASSIFIED_Q)
        q_priv = self.ledger.question("CANARY_UNCLASSIFIED_Q_111")
        with self.assertRaisesRegex(RIError, "not approved for public"):
            agent_api.research_overview(self.ledger, q_priv, remaining_ms=5000)
        with self.assertRaisesRegex(RIError, "not approved for public"):
            export_research_package(self.ledger, q_priv, self.folder / "denied_pkg",
                                    audience="public", public_only=True)

        # Public question with BOTH public AND private/holdout plans & counterexamples
        q = self.ledger.question("Public benchmark question")
        self.campaigns.set_question_visibility(q, self.key, Sensitivity.PUBLIC)
        h = self.ledger.hypothesis(q, "P", "F", "A")
        pub_c = self.campaigns.create(h, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=self.pub_ev,
                                      dataset=b'{"pub":1}', initial=b'{"v":0}', key=self.key,
                                      budget_ms=10_000, deadline=2000, sensitivity=Sensitivity.PUBLIC,
                                      metric=self.metric)
        priv_c = self.campaigns.create(h, Protocol((3, 4), "max", 1, -1, 1, 4, 2), evaluator=self.priv_ev,
                                       dataset=b'{"priv":"CANARY_DS_222"}', initial=b'{"v":10}', key=self.key,
                                       budget_ms=10_000, deadline=2000, sensitivity=Sensitivity.PRIVATE,
                                       metric=self.metric)
        # Public plan + run + claim
        t_pub = self.campaigns.propose(pub_c, b'{"v":4}', "pub cand", expected=digest(b'{"v":0}'), expected_revision=0)
        p_pub = self.discovery.plan(q, ResearchPlan(h, "PUBLIC_PLAN_VISIBLE", "pub disc", "pilot", 0.5, 0.5, 2000),
                                    validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
        self.discovery.bind_trial(q, p_pub, t_pub)
        r_pub = execute(self.campaigns, t_pub, "op", self.key, digest(self.pub_ev))
        o_pub = self.discovery.observe_run(q, t_pub, r_pub["run"], self.key, "pub obs")
        a_pub = self.discovery.assess(q, p_pub, "SUPPORTS", "pub ok", [o_pub])
        c_pub = self.discovery.claim(q, "op", "Public claim", "Public scope", [a_pub], [])

        # Private plan + opposing run + private counterexample against the public claim!
        t_priv = self.campaigns.propose(priv_c, b'{"v":5}', "CANARY_TRIAL_333",
                                        expected=digest(b'{"v":10}'), expected_revision=0)
        p_priv = self.discovery.plan(q, ResearchPlan(h, "CANARY_PRIV_PLAN_444", "CANARY_PRIV_DISC_555",
                                                     "pilot", 0.99, 0.99, 2000),
                                     validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
        self.discovery.bind_trial(q, p_priv, t_priv)
        r_priv = execute(self.campaigns, t_priv, "op", self.key, digest(self.priv_ev))
        o_priv = self.discovery.observe_run(q, t_priv, r_priv["run"], self.key, "CANARY_PRIV_OBS_666")
        a_priv = self.discovery.assess(q, p_priv, "OPPOSES", "CANARY_PRIV_ANALYSIS_777", [o_priv])
        ce_priv = self.discovery.counterexample(q, c_pub, a_priv, "CANARY_PRIV_CE_888")
        # Holdout plan (unbound!) must ALSO never leak into public overview or next_affordable_pending_plan
        self.discovery.plan(q, ResearchPlan(h, "CANARY_HOLDOUT_PLAN_999", "CANARY_HD_DISC", "holdout",
                                            0.99, 0.99, 100))

        overview = agent_api.research_overview(self.ledger, q, remaining_ms=5000)
        pkg_dir = self.folder / "pub_pkg"
        export_research_package(self.ledger, q, pkg_dir, audience="public", public_only=True,
                                formulas=("CANARY_UNAPPROVED_FORMULA",), replay_command="CANARY_UNAPPROVED_CMD")
        combined = (json.dumps(overview)
                    + (pkg_dir / "manifest.json").read_text(encoding="utf-8")
                    + (pkg_dir / "report.md").read_text(encoding="utf-8"))
        for canary in ("CANARY_DS_222", "CANARY_TRIAL_333", "CANARY_PRIV_PLAN_444", "CANARY_PRIV_DISC_555",
                       "CANARY_PRIV_OBS_666", "CANARY_PRIV_ANALYSIS_777", "CANARY_PRIV_CE_888",
                       "CANARY_HOLDOUT_PLAN_999", "CANARY_UNAPPROVED_FORMULA", "CANARY_UNAPPROVED_CMD",
                       ce_priv, a_priv, p_priv):
            self.assertNotIn(canary, combined)
        # Public plan IS visible, and public claim IS honestly marked CONTESTED via has_redacted_contestation!
        self.assertIn("PUBLIC_PLAN_VISIBLE", json.dumps(overview["plans"]))
        self.assertEqual(len(overview["active_claims"]), 0)
        self.assertEqual(len(overview["contested_claims"]), 1)
        self.assertTrue(overview["contested_claims"][0]["lifecycle"]["has_redacted_contestation"])

    def test_f61_and_f68_atomic_inbox_strict_mcp_types_and_rejection_feedback(self) -> None:
        q = self.ledger.question("Inbox workflow question")
        self.campaigns.set_question_visibility(q, self.key, Sensitivity.PUBLIC)
        h = self.ledger.hypothesis(q, "P", "F", "A")
        deadline = int(time.time()) + 3600
        pub_c = self.campaigns.create(h, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=self.pub_ev,
                                      dataset=b'{"i":1}', initial=b'{"v":0}', key=self.key,
                                      budget_ms=10_000, deadline=deadline, sensitivity=Sensitivity.PUBLIC,
                                      metric=self.metric)
        # Agent plan goes to inbox ONLY, NOT into authoritative Discovery plans!
        p_sub = agent_api.propose_plan(self.ledger, q, ResearchPlan(h, "inbox-plan", "d", "pilot", 0.5, 0.5, 2000))
        self.assertEqual(len(self.discovery.plan_states(q)), 0)
        # Operator rejects with internal reason + explicit public_note; Agent sees public_note ONLY (F72)
        self.campaigns.reject_agent_proposal(p_sub["id"], self.key, "internal operator note",
                                             public_note="insufficient discriminator")
        over = agent_api.research_overview(self.ledger, q)
        self.assertEqual(over["inbox"][0]["status"], "REJECTED")
        self.assertEqual(over["inbox"][0]["public_note"], "insufficient discriminator")
        self.assertNotIn("decision_reason", over["inbox"][0])
        # Duplicate submit is deduplicated
        p_sub2 = agent_api.propose_plan(self.ledger, q, ResearchPlan(h, "inbox-plan", "d", "pilot", 0.5, 0.5, 2000))
        self.assertTrue(p_sub2["deduplicated"])
        # Strict MCP validation rejects bool-as-int, float-as-int, and extra fields!
        bad_calls = [
            {"name": "ri_overview", "arguments": {"question": q, "remaining_ms": True}},
            {"name": "ri_overview", "arguments": {"question": q, "remaining_ms": 1.5}},
            {"name": "ri_brief", "arguments": {"campaign": pub_c, "extra": 1}},
            {"name": "ri_brief", "arguments": {"campaign": 123}},
        ]
        for call in bad_calls:
            reply = agent_api._call_tool(self.ledger, call)
            self.assertTrue(reply.get("isError"), f"expected schema error for {call}")
        # Reclassifying campaign to PRIVATE immediately blocks atomic submit_agent_candidate!
        with self.ledger.transaction() as db:
            self.campaigns._classify(db, digest(b'{"v":0}'), 1)
        with self.assertRaisesRegex(RIError, "PUBLIC campaign"):
            agent_api.propose_candidate(self.ledger, pub_c, b'{"v":4}', "r",
                                        expected=digest(b'{"v":0}'), expected_revision=0)

    def test_f62_and_f63_scope_tags_unverified_and_dynamic_contestation_with_inherited_revisions(self) -> None:
        q = self.ledger.question("Dynamic scientific state")
        h = self.ledger.hypothesis(q, "P", "F", "A")
        c = self.campaigns.create(h, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=self.pub_ev,
                                  dataset=b'{"s":1}', initial=b'{"v":0}', key=self.key,
                                  budget_ms=16_000, deadline=2000, sensitivity=Sensitivity.PUBLIC, metric=self.metric)

        def run_val(v: int, label: str, verdict: str) -> str:
            st = self.campaigns.status(c)
            t = self.campaigns.propose(c, canonical({"v": v}).encode(), label,
                                       expected=st["incumbent"], expected_revision=st["sequence"])
            pl = self.discovery.plan(q, ResearchPlan(h, label, "d", "pilot", 0.8, 0.8, 2000),
                                     validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
            self.discovery.bind_trial(q, pl, t)
            res = execute(self.campaigns, t, "op", self.key, digest(self.pub_ev))
            obs = self.discovery.observe_run(q, t, res["run"], self.key, label)
            return self.discovery.assess(q, pl, verdict, label, [obs])

        a_pos = run_val(4, "pos", "SUPPORTS")
        # F62: arbitrary scope_bounds marked scope_tags_verified=False; evaluated_population records seeds!
        prop1 = self.discovery.proposition(q, EmpiricalProposition(
            h, "score", "pts", "max", "min_paired_signed_effect", "all_tested_paired_seeds",
            digest(b'{"v":0}'), digest(canonical({"v": 4}).encode()), (digest(b'{"s":1}'),), 2.0,
            ("all_vla_models",),
        ), [a_pos], [])
        p1_rec = next(r for r in self.discovery.records(q) if r["id"] == prop1)
        self.assertFalse(p1_rec["scope_tags_verified"])
        self.assertEqual(p1_rec["evaluated_population"][0]["seeds"], [1, 2])
        self.assertEqual(p1_rec["qualification"], "PROTOCOL_SUPPORTED")

        # Add two direct opposing assessments on the SAME (baseline=0, candidate=4, metric=score) in an opposing regime
        opp_ev = b"def score(config, dataset, seed): return -config['v'] + seed # opposing regime\n"
        c_opp1 = self.campaigns.create(h, Protocol((3, 4), "max", 1, -1, 1, 4, 2), evaluator=opp_ev,
                                       dataset=b'{"s":2}', initial=b'{"v":0}', key=self.key,
                                       budget_ms=16_000, deadline=2000, sensitivity=Sensitivity.PUBLIC,
                                       metric=self.metric)
        c_opp2 = self.campaigns.create(h, Protocol((5, 6), "max", 1, -1, 1, 4, 2), evaluator=opp_ev,
                                       dataset=b'{"s":3}', initial=b'{"v":0}', key=self.key,
                                       budget_ms=16_000, deadline=2000, sensitivity=Sensitivity.PUBLIC,
                                       metric=self.metric)

        def run_opp(camp_id: str, label: str) -> str:
            t = self.campaigns.propose(camp_id, canonical({"v": 4}).encode(), label,
                                       expected=digest(b'{"v":0}'), expected_revision=0)
            pl = self.discovery.plan(q, ResearchPlan(h, label, "d", "counterexample", 0.8, 0.8, 2000),
                                     validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
            self.discovery.bind_trial(q, pl, t)
            res = execute(self.campaigns, t, "op", self.key, digest(opp_ev))
            obs = self.discovery.observe_run(q, t, res["run"], self.key, label)
            return self.discovery.assess(q, pl, "OPPOSES", label, [obs])

        a_neg1 = run_opp(c_opp1, "neg1")
        a_neg2 = run_opp(c_opp2, "neg2")
        # F63: old prop1 dynamically becomes CONTESTED (stale_due_to_new_oppositions=True)!
        pstates = self.discovery.proposition_states(q)
        self.assertEqual(pstates[prop1]["current_status"], "CONTESTED")
        self.assertTrue(pstates[prop1]["stale_due_to_new_oppositions"])
        # Listing opposition in opposes STILL yields CONTESTED (not PROTOCOL_SUPPORTED!)
        prop_listed = self.discovery.proposition(q, EmpiricalProposition(
            h, "score", "pts", "max", "min_paired_signed_effect", "all_tested_paired_seeds",
            digest(b'{"v":0}'), digest(canonical({"v": 4}).encode()), (digest(b'{"s":1}'),), 2.0,
            ("tested",),
        ), [a_pos], [a_neg1])
        self.assertEqual(next(r for r in self.discovery.records(q) if r["id"] == prop_listed)["qualification"],
                         "CONTESTED")

        # Claim revision chain resolving inherited counterexample (orig -> rev1 -> rev2) + fork blocked
        orig = self.discovery.claim(q, "op", "Original", "All", [a_pos], [])
        ce1 = self.discovery.counterexample(q, orig, a_neg1, "neg1")
        ce2 = self.discovery.counterexample(q, orig, a_neg2, "neg2")
        rev1 = self.discovery.claim(q, "op", "Rev1", "No neg1", [a_pos], [a_neg1])
        self.discovery.revise_claim(q, orig, rev1, ce1, "excluded neg1")
        # Attempting to fork orig a second time is rejected
        fork = self.discovery.claim(q, "op", "Fork", "Fork scope", [a_pos], [a_neg2])
        with self.assertRaisesRegex(RIError, "already superseded"):
            self.discovery.revise_claim(q, orig, fork, ce2, "fork attempt")
        # Rev2 on rev1 resolves inherited ce2 cleanly!
        rev2 = self.discovery.claim(q, "op", "Rev2", "No neg1 or neg2", [a_pos], [a_neg1, a_neg2])
        self.discovery.revise_claim(q, rev1, rev2, ce2, "excluded inherited neg2")
        cstates = self.discovery.claim_states(q)
        self.assertEqual(cstates[orig]["status"], "SUPERSEDED")
        self.assertEqual(cstates[rev1]["status"], "SUPERSEDED")
        self.assertEqual(cstates[rev2]["status"], "ACTIVE")

    def test_f64_renamed_family_same_generator_blocked_and_open_replay_not_blind_sealed(self) -> None:
        q1 = self.ledger.question("Q1")
        h1 = self.ledger.hypothesis(q1, "P", "F", "A")
        gen = digest(self.priv_ev)
        s1 = self.campaigns.register_split(self.key, family="fam_A", split_name="s1", dataset=b'{"x":1}',
                                           seeds=(51, 52), sample_ids=("a1", "a2"), generator=gen, sealed=True)
        # Same generator + overlapping seeds with DIFFERENT family, sample_ids, and dataset metadata MUST fail!
        with self.assertRaisesRegex(RIError, "same generator"):
            self.campaigns.register_split(self.key, family="fam_B_renamed", split_name="s2",
                                          dataset=b'{"x":1,"note":"meta"}', seeds=(51, 52),
                                          sample_ids=("b1", "b2"), generator=gen, sealed=True)
        # Previously PUBLIC campaign dataset+seeds CANNOT be relabeled as OPERATOR_DECLARED_SEALED!
        self.campaigns.create(h1, Protocol((61, 62), "max", 1, -1, 1, 4, 2), evaluator=self.pub_ev,
                              dataset=b'{"public_data":9}', initial=b'{"v":0}', key=self.key,
                              budget_ms=6000, deadline=2000, sensitivity=Sensitivity.PUBLIC, metric=self.metric)
        with self.assertRaisesRegex(RIError, "previously public"):
            self.campaigns.register_split(self.key, family="relabel", split_name="sneak",
                                          dataset=b'{"public_data":9}', seeds=(61, 62),
                                          sealed=True, exposure_mode="OPERATOR_DECLARED_SEALED")
        # OPEN_REPLAY holdout produces OPEN_REPLAY_CONSUMED (sealed_holdout_verified=False), NOT blind sealed!
        s_open = self.campaigns.register_split(self.key, family="open-fam", split_name="open-h",
                                               dataset=b'{"open":1}', seeds=(71, 72),
                                               generator=digest(self.pub_ev), sealed=True,
                                               exposure_mode="OPEN_REPLAY")
        c_open = self.campaigns.create(h1, Protocol((71, 72), "max", 1, -1, 1, 4, 2), evaluator=self.pub_ev,
                                       dataset=b'{"open":1}', initial=b'{"v":0}', key=self.key,
                                       budget_ms=6000, deadline=2000, data_purpose=DataPurpose.FINAL_HOLDOUT,
                                       metric=self.metric, split_id=s_open)
        t_open = self.campaigns.propose(c_open, b'{"v":4}', "r", expected=digest(b'{"v":0}'), expected_revision=0)
        pl_open = self.discovery.plan(q1, ResearchPlan(h1, "open holdout", "d", "holdout", 0.9, 0.9, 2000),
                                      validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
        self.discovery.bind_trial(q1, pl_open, t_open)
        self.campaigns.authorize_final(t_open, self.key, require_sealed_split=True)
        res = execute(self.campaigns, t_open, "op", self.key, digest(self.pub_ev))
        obs = self.discovery.observe_run(q1, t_open, res["run"], self.key, "open")
        ass = self.discovery.assess(q1, pl_open, "SUPPORTS", "ok", [obs])
        prop = self.discovery.proposition(q1, EmpiricalProposition(
            h1, "score", "pts", "max", "min_paired_signed_effect", "all_tested_paired_seeds",
            digest(b'{"v":0}'), digest(b'{"v":4}'), (s_open,), 2.0, ("open_replay",),
        ), [ass], [])
        prop_rec = next(r for r in self.discovery.records(q1) if r["id"] == prop)
        self.assertEqual(prop_rec["holdout_attestation"], "OPEN_REPLAY_CONSUMED")
        self.assertFalse(prop_rec["sealed_holdout_verified"])
        self.assertNotEqual(s1, s_open)

    def test_f65_confirmatory_report_idempotent_recovery_and_standalone_final_refusal(self) -> None:
        sys.path.insert(0, str(ROOT / "evaluation"))
        import flow_verification as fv

        proto = self.folder / "proto.json"
        doc = fv.freeze()
        doc["splits"]["final"] = [9201, 9202]
        proto.write_text(json.dumps(doc), encoding="utf-8")
        # Standalone unsealed run refuses final split by default
        with self.assertRaisesRegex(ValueError, "refuses final split"):
            fv.run(proto, "final", self.folder / "bad.json")
        # RI-bound sealed run writes receipt-matched report; idempotent recovery works without new holdout!
        db = self.folder / "flow_f65.sqlite3"
        out1 = self.folder / "rep1.json"
        rep1 = fv.run_ri_confirmatory(db, self.key, proto, "final", out1, mode="sealed-confirmatory")
        self.assertTrue(rep1["primary_metric_authenticated_by_receipt"])
        out_recovered = self.folder / "rep_recovered.json"
        rep2 = fv.build_confirmatory_report(db, self.key, proto, "final",
                                            rep1["ri_binding"]["trial"], rep1["ri_binding"]["run"],
                                            out_recovered, mode="sealed-confirmatory")
        self.assertEqual(rep1["receipt_sha256"], rep2["receipt_sha256"])
        self.assertEqual(rep1["receipt_scores_by_seed"], rep2["receipt_scores_by_seed"])

    def test_f66_structured_review_dossier_rejects_substring_and_tracks_freshness(self) -> None:
        q = self.ledger.question("Review completeness")
        h = self.ledger.hypothesis(q, "P", "F", "A")
        c = self.campaigns.create(h, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=self.pub_ev,
                                  dataset=b'{"r":1}', initial=b'{"v":0}', key=self.key,
                                  budget_ms=12_000, deadline=2000, metric=self.metric)

        def run_v(v: int, label: str, verdict: str) -> str:
            st = self.campaigns.status(c)
            t = self.campaigns.propose(c, canonical({"v": v}).encode(), label,
                                       expected=st["incumbent"], expected_revision=st["sequence"])
            pl = self.discovery.plan(q, ResearchPlan(h, label, "d", "pilot", 0.8, 0.8, 2000),
                                     validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
            self.discovery.bind_trial(q, pl, t)
            res = execute(self.campaigns, t, "op", self.key, digest(self.pub_ev))
            obs = self.discovery.observe_run(q, t, res["run"], self.key, label)
            return self.discovery.assess(q, pl, verdict, label, [obs])

        a_pos = run_v(4, "pos", "SUPPORTS")
        a_neg = run_v(-4, "neg", "OPPOSES")
        claim = self.discovery.claim(q, "op", "Stmt", "Scope", [a_pos], [], author_session="auth-1")
        ce = self.discovery.counterexample(q, claim, a_neg, "neg scope")
        # Opaque substring mention in free-text note MUST BE REJECTED (F66)!
        with self.assertRaisesRegex(RIError, "omits recorded counterexamples"):
            self.discovery.review_packet(q, claim, {"note": f"see {ce}"})
        # Structured inclusion passes and embeds full readable evidence_dossier
        req, pkt = self.discovery.review_packet(q, claim, {"counterexamples": [ce]})
        self.assertIn("evidence_dossier", pkt)
        self.assertEqual(len(pkt["evidence_dossier"]["recorded_counterexamples"]), 1)
        reply = {"correctness": "partial", "novelty": "low", "significance": "bounded",
                 "reproducibility": "ok", "publication_readiness": "low",
                 "alternatives": "alt", "disposition": "REVISE", "nonce": pkt["nonce"]}
        trace = "\n".join(map(canonical, [
            {"type": "thread.started", "thread_id": "rev-1"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": canonical(reply)}},
            {"type": "turn.completed"},
        ])).encode()
        rev = self.discovery.record_review_trace(q, req, pkt, trace, trace_origin="OPERATOR_CAPTURED_CLI")
        rev_rec = next(r for r in self.discovery.records(q) if r["id"] == rev)
        self.assertEqual(rev_rec["origin_attestation"], "OPERATOR_DECLARATION_NOT_CRYPTOGRAPHIC_PROOF")
        self.assertEqual(self.discovery.review_freshness(q, rev)["freshness"], "CURRENT")
        # New counterexample after snapshot makes prior review STALE_NEW_EVIDENCE
        self.discovery.counterexample(q, claim, a_neg, "later scope")
        self.assertEqual(self.discovery.review_freshness(q, rev)["freshness"], "STALE_NEW_EVIDENCE")

    def test_f67_atomic_non_overwriting_replayable_package_and_offline_tamper_detection(self) -> None:
        q = self.ledger.question("Replayable package test")
        self.campaigns.set_question_visibility(q, self.key, Sensitivity.PUBLIC)
        h = self.ledger.hypothesis(q, "P", "F", "A")
        c = self.campaigns.create(h, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=self.pub_ev,
                                  dataset=b'{"p":1}', initial=b'{"v":0}', key=self.key,
                                  budget_ms=6000, deadline=2000, sensitivity=Sensitivity.PUBLIC, metric=self.metric)
        t = self.campaigns.propose(c, b'{"v":4}', "r", expected=digest(b'{"v":0}'), expected_revision=0)
        pl = self.discovery.plan(q, ResearchPlan(h, "run", "d", "pilot", 0.8, 0.8, 2000),
                                 validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
        self.discovery.bind_trial(q, pl, t)
        res = execute(self.campaigns, t, "op", self.key, digest(self.pub_ev))
        obs = self.discovery.observe_run(q, t, res["run"], self.key, "obs")
        self.discovery.assess(q, pl, "SUPPORTS", "ok", [obs])
        pkg = self.folder / "atomic_pkg"
        meta = export_research_package(self.ledger, q, pkg, audience="public", package_mode="REPLAYABLE_PACKAGE")
        self.assertGreater(meta["exported_assets"], 0)
        # Refuses overwrite of existing destination
        with self.assertRaisesRegex(RIError, "already exists"):
            export_research_package(self.ledger, q, pkg, audience="public", package_mode="REPLAYABLE_PACKAGE")
        # Offline verification succeeds without touching ledger DB
        verified = verify_research_package(pkg)
        self.assertTrue(verified["verified"])
        # Tampering with report.md is detected offline
        (pkg / "report.md").write_text("tampered", encoding="utf-8")
        with self.assertRaisesRegex(RIError, "tampered"):
            verify_research_package(pkg)
        # CLI verify-package exits non-zero on tampered package
        proc = subprocess.run([sys.executable, "-m", "ri", "discovery", "verify-package", str(pkg)],
                              cwd=ROOT, capture_output=True, text=True, check=False, timeout=15)
        self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
