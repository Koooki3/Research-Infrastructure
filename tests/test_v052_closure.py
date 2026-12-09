"""Concurrency, visibility, claim-semantics, and replay closure tests for RI v0.5.2 (F71-F78)."""
from __future__ import annotations

from contextlib import closing
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from ri import agent_api
from ri.campaign import Campaigns, Sensitivity
from ri.campaign_runner import execute
from ri.contracts import MetricContract, Protocol, RIError, canonical, digest
from ri.discovery import (Discovery, EmpiricalProposition, LiteratureEvidence,
                          ResearchPlan, ValidationContract)
from ri.ledger import Ledger
from ri.report import export_research_package, replay_research_package, verify_research_package

ROOT = Path(__file__).resolve().parents[1]


class V052ClosureTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.now = 1000
        self.ledger = Ledger(self.folder / "v052.sqlite3", lambda: self.now)
        self.ledger.init("algorithm")
        self.campaigns = Campaigns(self.ledger)
        self.discovery = Discovery(self.ledger)
        self.key = bytes(range(32))
        self.other_key = bytes(range(32, 64))
        self.ev = b"def score(config, dataset, seed): return config['v'] + seed\n"
        self.metric = MetricContract("score", "pts", "max")

    def test_f71_transactional_inbox_accept_reject_race_crash_and_terminal_dedup(self) -> None:
        q = self.ledger.question("F71 atomic inbox")
        self.campaigns.set_question_visibility(q, self.key, Sensitivity.PUBLIC)
        h = self.ledger.hypothesis(q, "P", "F", "A")
        deadline = int(time.time()) + 3600
        c = self.campaigns.create(h, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=self.ev,
                                  dataset=b'{"f":71}', initial=b'{"v":0}', key=self.key,
                                  budget_ms=12_000, deadline=deadline, sensitivity=Sensitivity.PUBLIC,
                                  metric=self.metric)
        sub = agent_api.propose_candidate(self.ledger, c, b'{"v":5}', "race cand",
                                          expected=digest(b'{"v":0}'), expected_revision=0)

        # 1. Wrong key rejected with zero side effects
        with self.assertRaisesRegex(RIError, "authority"):
            self.campaigns.accept_agent_proposal(sub["id"], self.other_key)
        self.assertEqual(len(self.campaigns.status(c)["history"]), 0)

        # 2. Barrier-synchronized accept vs reject across two connections: exactly one wins, zero orphans!
        barrier = threading.Barrier(2)
        outcomes: dict[str, Any] = {}

        def do_accept() -> None:
            l1 = Ledger(self.ledger.path)
            c1 = Campaigns(l1)
            barrier.wait(timeout=5)
            try:
                outcomes["accept"] = c1.accept_agent_proposal(sub["id"], self.key, reason="op-A")
            except RIError as err:
                outcomes["accept_err"] = str(err)

        def do_reject() -> None:
            l2 = Ledger(self.ledger.path)
            c2 = Campaigns(l2)
            barrier.wait(timeout=5)
            try:
                outcomes["reject"] = c2.reject_agent_proposal(sub["id"], self.key, "op-B reject")
            except RIError as err:
                outcomes["reject_err"] = str(err)

        t1, t2 = threading.Thread(target=do_accept), threading.Thread(target=do_reject)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        self.assertEqual(("accept" in outcomes) + ("reject" in outcomes), 1)
        inbox = self.campaigns.list_agent_inbox(c)
        history = self.campaigns.status(c)["history"]
        if "reject" in outcomes:
            self.assertEqual(inbox[0]["status"], "REJECTED")
            self.assertEqual(len(history), 0, "REJECTED inbox item must NEVER leave an orphan authoritative trial!")
            # Re-submitting identical rejected proposal returns real terminal state REJECTED, not PENDING!
            resub = agent_api.propose_candidate(self.ledger, c, b'{"v":5}', "race cand",
                                                expected=digest(b'{"v":0}'), expected_revision=0)
            self.assertTrue(resub["deduplicated"])
            self.assertEqual(resub["state"], "REJECTED")
        else:
            self.assertEqual(inbox[0]["status"], "ACCEPTED")
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["trial"], outcomes["accept"]["accepted_id"])
            resub = agent_api.propose_candidate(self.ledger, c, b'{"v":5}', "race cand",
                                                expected=digest(b'{"v":0}'), expected_revision=0)
            self.assertTrue(resub["deduplicated"])
            self.assertEqual(resub["state"], "ACCEPTED")

        # 3. Double accept is idempotent with single authoritative plan
        p_sub = agent_api.propose_plan(self.ledger, q, ResearchPlan(h, "p-double", "d", "pilot", 0.5, 0.5, 2000))
        a1 = self.campaigns.accept_agent_proposal(p_sub["id"], self.key, reason="first")
        a2 = self.campaigns.accept_agent_proposal(p_sub["id"], self.key, reason="second")
        self.assertEqual(a1["accepted_id"], a2["accepted_id"])
        self.assertTrue(a2["idempotent"])
        self.assertEqual(len(self.discovery.plan_states(q)), 1)

        # 4. Simulated crash mid-transaction rolls back authoritative object cleanly (zero orphan!)
        p_crash = agent_api.propose_plan(self.ledger, q, ResearchPlan(h, "p-crash", "d", "pilot", 0.5, 0.5, 2000))
        orig_clock = self.ledger.clock

        def boom() -> float:
            raise RuntimeError("simulated crash before commit")

        self.ledger.clock = boom
        try:
            with self.assertRaisesRegex(RuntimeError, "simulated crash"):
                self.campaigns.accept_agent_proposal(p_crash["id"], self.key)
        finally:
            self.ledger.clock = orig_clock
        self.assertEqual(len(self.discovery.plan_states(q)), 1)
        self.assertEqual(next(x for x in self.campaigns.list_agent_inbox(q) if x["id"] == p_crash["id"])["status"],
                         "PENDING")

        # 5. Stale incumbent on accept fails cleanly without corrupting inbox
        c2 = self.campaigns.create(h, Protocol((3, 4), "max", 1, -1, 1, 4, 2), evaluator=self.ev,
                                   dataset=b'{"f":710}', initial=b'{"v":0}', key=self.key,
                                   budget_ms=12_000, deadline=deadline, sensitivity=Sensitivity.PUBLIC,
                                   metric=self.metric)
        stale_sub = agent_api.propose_candidate(self.ledger, c2, b'{"v":3}', "stale cand",
                                                expected=digest(b'{"v":0}'), expected_revision=0)
        # Advance incumbent directly before accepting stale_sub
        t_win = self.campaigns.propose(c2, b'{"v":6}', "winner", expected=digest(b'{"v":0}'), expected_revision=0)
        execute(self.campaigns, t_win, "op", self.key, digest(self.ev))
        with self.assertRaisesRegex(RIError, "incumbent"):
            self.campaigns.accept_agent_proposal(stale_sub["id"], self.key)

    def test_f72_unified_question_visibility_authority_revocation_and_public_notes(self) -> None:
        q = self.ledger.question("CANARY_F72_PRIVATE_Q")
        h = self.ledger.hypothesis(q, "P", "F", "A")
        deadline = int(time.time()) + 3600
        # Create a PUBLIC campaign under an UNCLASSIFIED (default-closed!) question
        c = self.campaigns.create(h, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=self.ev,
                                  dataset=b'{"canary":"CANARY_F72_DS"}', initial=b'{"v":0}', key=self.key,
                                  budget_ms=12_000, deadline=deadline, sensitivity=Sensitivity.PUBLIC,
                                  metric=self.metric)
        t = self.campaigns.propose(c, b'{"v":4}', "CANARY_F72_TRIAL", expected=digest(b'{"v":0}'), expected_revision=0)
        res = execute(self.campaigns, t, "op", self.key, digest(self.ev))

        # 1. Wrong key CANNOT classify question once a grant/campaign exists under it!
        with self.assertRaisesRegex(RIError, "authority"):
            self.campaigns.set_question_visibility(q, self.other_key, Sensitivity.PUBLIC)

        # 2. EVERY public endpoint MUST refuse while question is unclassified (default-closed!)
        with self.assertRaisesRegex(RIError, "PUBLIC question"):
            agent_api.public_brief(self.ledger, c)
        with self.assertRaisesRegex(RIError, "PUBLIC question"):
            self.campaigns.publish_public_feedback(t, res["run"], self.key)
        with self.assertRaisesRegex(RIError, "PUBLIC question"):
            agent_api.propose_candidate(self.ledger, c, b'{"v":8}', "r",
                                        expected=digest(b'{"v":4}'), expected_revision=1)
        with self.assertRaisesRegex(RIError, "not approved"):
            agent_api.propose_plan(self.ledger, q, ResearchPlan(h, "p", "d", "pilot", 0.5, 0.5, 2000))
        with self.assertRaisesRegex(RIError, "not approved"):
            agent_api.research_overview(self.ledger, q)
        mcp_err = agent_api._call_tool(self.ledger, {"name": "ri_brief", "arguments": {"campaign": c}})
        self.assertTrue(mcp_err.get("isError"))
        self.assertNotIn("CANARY_F72", json.dumps(mcp_err))

        # 3. Legitimate key approves PUBLIC -> endpoints work; wrong key still rejected on idempotent call!
        self.campaigns.set_question_visibility(q, self.key, Sensitivity.PUBLIC, reason="release")
        with self.assertRaisesRegex(RIError, "authority"):
            self.campaigns.set_question_visibility(q, self.other_key, Sensitivity.PUBLIC)
        self.assertEqual(agent_api.public_brief(self.ledger, c)["candidate_configuration"], {"v": 4})
        self.campaigns.publish_public_feedback(t, res["run"], self.key)
        self.assertEqual(agent_api.public_feedback(self.ledger, res["run"])["run"], res["run"])

        # 4. Internal decision_reason NEVER leaks into public overview; only explicit public_note is visible
        p_sub = agent_api.propose_plan(self.ledger, q, ResearchPlan(h, "pub-p", "d", "pilot", 0.5, 0.5, 2000))
        self.campaigns.reject_agent_proposal(p_sub["id"], self.key, "CANARY_INTERNAL_REASON_SECRET",
                                             public_note="please narrow hypothesis")
        over = agent_api.research_overview(self.ledger, q)
        self.assertEqual(over["snapshot_consistency"], "SINGLE_READ_TRANSACTION")
        self.assertNotIn("CANARY_INTERNAL_REASON_SECRET", json.dumps(over))
        self.assertEqual(over["inbox"][0]["public_note"], "please narrow hypothesis")

        # 5. Revoking PUBLIC -> PRIVATE immediately closes future reads on ALL public endpoints!
        rev = self.campaigns.set_question_visibility(q, self.key, Sensitivity.PRIVATE, reason="retracted")
        self.assertEqual(rev["visibility"], "PRIVATE")
        with self.assertRaisesRegex(RIError, "PUBLIC question"):
            agent_api.public_brief(self.ledger, c)
        with self.assertRaisesRegex(RIError, "PUBLIC question"):
            agent_api.public_feedback(self.ledger, res["run"])
        with self.assertRaisesRegex(RIError, "not approved"):
            agent_api.research_overview(self.ledger, q)
        self.assertEqual(self.campaigns.list_agent_inbox(q, public_only=True), [])

    def test_f73_concurrent_revise_claim_prevents_fork_and_detects_legacy_fork(self) -> None:
        q = self.ledger.question("F73 concurrent claim revision")
        h = self.ledger.hypothesis(q, "P", "F", "A")
        c = self.campaigns.create(h, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=self.ev,
                                  dataset=b'{"r":73}', initial=b'{"v":0}', key=self.key,
                                  budget_ms=16_000, deadline=2000, metric=self.metric)

        def run_t(v: int, label: str, verdict: str) -> str:
            st = self.campaigns.status(c)
            t = self.campaigns.propose(c, canonical({"v": v}).encode(), label,
                                       expected=st["incumbent"], expected_revision=st["sequence"])
            pl = self.discovery.plan(q, ResearchPlan(h, label, "d", "pilot", 0.5, 0.5, 2000),
                                     validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
            self.discovery.bind_trial(q, pl, t)
            r = execute(self.campaigns, t, "op", self.key, digest(self.ev))
            o = self.discovery.observe_run(q, t, r["run"], self.key, label)
            return self.discovery.assess(q, pl, verdict, label, [o])

        a_pos = run_t(4, "pos", "SUPPORTS")
        a_neg = run_t(-4, "neg", "OPPOSES")
        orig = self.discovery.claim(q, "op", "Original", "All", [a_pos], [])
        ce = self.discovery.counterexample(q, orig, a_neg, "neg")
        rev_a = self.discovery.claim(q, "op", "Rev A", "Scope A", [a_pos], [a_neg])
        rev_b = self.discovery.claim(q, "op", "Rev B", "Scope B", [a_pos], [a_neg])

        barrier = threading.Barrier(2)
        results: list[str] = []
        errors: list[str] = []

        def worker(target_claim: str, res_text: str) -> None:
            d = Discovery(Ledger(self.ledger.path))
            barrier.wait(timeout=5)
            try:
                results.append(d.revise_claim(q, orig, target_claim, ce, res_text))
            except RIError as err:
                errors.append(str(err))

        t1 = threading.Thread(target=worker, args=(rev_a, "res A"))
        t2 = threading.Thread(target=worker, args=(rev_b, "res B"))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        self.assertEqual(len(results), 1, f"expected single winner, got results={results}, errors={errors}")
        self.assertEqual(len(errors), 1)
        states = self.discovery.claim_states(q)
        self.assertEqual(len(states[orig]["superseded_by_all"]), 1)
        self.assertFalse(states[orig]["has_historical_fork"])
        with self.ledger.transaction(write=False) as db:
            idx_sql = db.execute("SELECT sql FROM sqlite_master WHERE name='discovery_claim_revision_once'").fetchone()
        self.assertIsNotNone(idx_sql)
        self.assertIn("UNIQUE INDEX", idx_sql[0])

        # Legacy DB with pre-existing historical fork still opens and flags has_historical_fork=True
        legacy_db = self.folder / "legacy_fork.sqlite3"
        legacy_ledger = Ledger(legacy_db, lambda: self.now)
        legacy_ledger.init("algorithm")
        ld = Discovery(legacy_ledger)
        lq = legacy_ledger.question("Legacy fork q")
        lh = legacy_ledger.hypothesis(lq, "P", "F", "A")
        lc = Campaigns(legacy_ledger).create(lh, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=self.ev,
                                             dataset=b'{"lf":1}', initial=b'{"v":0}', key=self.key,
                                             budget_ms=12_000, deadline=2000, metric=self.metric)
        t_p = Campaigns(legacy_ledger).propose(lc, b'{"v":4}', "p", expected=digest(b'{"v":0}'), expected_revision=0)
        pl_p = ld.plan(lq, ResearchPlan(lh, "p", "d", "pilot", 0.5, 0.5, 2000),
                       validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
        ld.bind_trial(lq, pl_p, t_p)
        rp = execute(Campaigns(legacy_ledger), t_p, "op", self.key, digest(self.ev))
        ap = ld.assess(lq, pl_p, "SUPPORTS", "ok", [ld.observe_run(lq, t_p, rp["run"], self.key, "ok")])
        t_n = Campaigns(legacy_ledger).propose(lc, b'{"v":-4}', "n", expected=digest(b'{"v":4}'), expected_revision=1)
        pl_n = ld.plan(lq, ResearchPlan(lh, "n", "d", "pilot", 0.5, 0.5, 2000),
                       validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
        ld.bind_trial(lq, pl_n, t_n)
        rn = execute(Campaigns(legacy_ledger), t_n, "op", self.key, digest(self.ev))
        an = ld.assess(lq, pl_n, "OPPOSES", "bad", [ld.observe_run(lq, t_n, rn["run"], self.key, "bad")])
        c0 = ld.claim(lq, "op", "C0", "S0", [ap], [])
        ce0 = ld.counterexample(lq, c0, an, "bad")
        c1 = ld.claim(lq, "op", "C1", "S1", [ap], [an])
        c2 = ld.claim(lq, "op", "C2", "S2", [ap], [an])
        ld.revise_claim(lq, c0, c1, ce0, "r1")
        # Simulate pre-v0.5.2 DB that already contained two claim_revision rows for c0
        with closing(sqlite3.connect(legacy_db)) as raw:
            with raw:
                raw.execute("DROP INDEX discovery_claim_revision_once")
                from ri.contracts import identity
                fork_payload = {"original": c0, "revised": c2, "counterexample": ce0,
                                "resolved_counterexamples": [ce0], "remaining_counterexamples": [],
                                "exclusion_verification": "INTERPRETIVE_UNVERIFIED_REQUIRES_REVIEW", "resolution": "r2"}
                fid = identity(["discovery-v1", lq, "claim_revision", fork_payload])
                raw.execute("INSERT INTO discovery_records VALUES (?, ?, 'claim_revision', ?)",
                            (fid, lq, canonical(fork_payload)))
        ld_reopened = Discovery(Ledger(legacy_db, lambda: self.now))
        self.assertTrue(ld_reopened.claim_states(lq)[c0]["has_historical_fork"])

    def test_f74_scoped_opposition_matching_and_three_axis_claim_status(self) -> None:
        q = self.ledger.question("F74 scoped opposition")
        h = self.ledger.hypothesis(q, "P", "F", "A")
        m_a = MetricContract("metric_a", "u", "max")
        m_b = MetricContract("metric_b", "u", "max")
        ev_pos = b"def score(config, dataset, seed): return config['v'] + seed # pos\n"
        ev_neg = b"def score(config, dataset, seed): return -config['v'] + seed # neg\n"
        c_a = self.campaigns.create(h, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=ev_pos,
                                    dataset=b'{"m":"a"}', initial=b'{"v":0}', key=self.key,
                                    budget_ms=12_000, deadline=2000, metric=m_a)
        c_b = self.campaigns.create(h, Protocol((3, 4), "max", 1, -1, 1, 4, 2), evaluator=ev_neg,
                                    dataset=b'{"m":"b"}', initial=b'{"v":0}', key=self.key,
                                    budget_ms=12_000, deadline=2000, metric=m_b)
        c_a_neg = self.campaigns.create(h, Protocol((5, 6), "max", 1, -1, 1, 4, 2), evaluator=ev_neg,
                                        dataset=b'{"m":"a_neg"}', initial=b'{"v":0}', key=self.key,
                                        budget_ms=12_000, deadline=2000, metric=m_a)

        def run_one(camp: str, ev_b: bytes, mc: MetricContract, v: int, label: str, verdict: str) -> str:
            t = self.campaigns.propose(camp, canonical({"v": v}).encode(), label,
                                       expected=digest(b'{"v":0}'), expected_revision=0)
            pl = self.discovery.plan(q, ResearchPlan(h, label, "d", "pilot", 0.5, 0.5, 2000),
                                     validation=ValidationContract(mc.name, 2, -2, unit=mc.unit, direction="max"))
            self.discovery.bind_trial(q, pl, t)
            r = execute(self.campaigns, t, "op", self.key, digest(ev_b))
            return self.discovery.assess(q, pl, verdict, label, [self.discovery.observe_run(q, t, r["run"], self.key, label)])

        a_pos = run_one(c_a, ev_pos, m_a, 4, "support-a", "SUPPORTS")
        # Different metric (metric_b) OPPOSES under same hypothesis
        a_diff_metric = run_one(c_b, ev_neg, m_b, 4, "oppose-b", "OPPOSES")
        # Different candidate (v=9) OPPOSES on metric_a under same hypothesis
        a_diff_cand = run_one(c_a_neg, ev_neg, m_a, 9, "oppose-other-cand", "OPPOSES")

        prop_a = self.discovery.proposition(q, EmpiricalProposition(
            h, "metric_a", "u", "max", "min_paired_signed_effect", "all_tested_paired_seeds",
            digest(b'{"v":0}'), digest(canonical({"v": 4}).encode()), (digest(b'{"m":"a"}'),), 2.0, ("regime_a",),
        ), [a_pos], [])
        pstates = self.discovery.proposition_states(q)
        # Neither different metric nor different candidate falsely contests prop_a!
        self.assertEqual(pstates[prop_a]["current_evidence_status"], "PROTOCOL_SUPPORTED")
        related_reasons = {item["id"]: item["reason"] for item in pstates[prop_a]["related_hypothesis_oppositions"]}
        self.assertEqual(related_reasons[a_diff_metric], "DIFFERENT_METRIC")
        self.assertEqual(related_reasons[a_diff_cand], "DIFFERENT_CANDIDATE_OR_BASELINE")

        # Now add a DIRECT matching opposition (same hypothesis, metric_a, baseline=0, candidate=4)
        a_direct_opp = run_one(c_a_neg, ev_neg, m_a, 4, "oppose-same-cand", "OPPOSES")
        pstates2 = self.discovery.proposition_states(q)
        self.assertEqual(pstates2[prop_a]["current_evidence_status"], "CONTESTED")
        self.assertTrue(pstates2[prop_a]["stale_due_to_new_oppositions"])

        # Claim acknowledging direct opposition has lifecycle=ACTIVE but current_evidence_status=CONTESTED!
        c_ack = self.discovery.claim(q, "op", "Acknowledged", "Narrow", [a_pos], [a_direct_opp], proposition=prop_a)
        cst = self.discovery.claim_states(q)[c_ack]
        self.assertEqual(cst["lifecycle"], "ACTIVE")
        self.assertEqual(cst["current_evidence_status"], "CONTESTED")
        self.assertFalse(cst["scientifically_uncontested"])

    def test_f75_package_tiers_symlink_rejection_and_db_free_score_replay(self) -> None:
        q = self.ledger.question("F75 replayable package")
        self.campaigns.set_question_visibility(q, self.key, Sensitivity.PUBLIC)
        h = self.ledger.hypothesis(q, "P", "F", "A")
        c = self.campaigns.create(h, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=self.ev,
                                  dataset=b'{"p":75}', initial=b'{"v":0}', key=self.key,
                                  budget_ms=12_000, deadline=2000, sensitivity=Sensitivity.PUBLIC,
                                  metric=self.metric)
        t = self.campaigns.propose(c, b'{"v":4}', "r", expected=digest(b'{"v":0}'), expected_revision=0)
        pl = self.discovery.plan(q, ResearchPlan(h, "p", "d", "pilot", 0.8, 0.8, 2000),
                                 validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
        self.discovery.bind_trial(q, pl, t)
        res = execute(self.campaigns, t, "op", self.key, digest(self.ev))
        obs = self.discovery.observe_run(q, t, res["run"], self.key, "obs")
        self.discovery.assess(q, pl, "SUPPORTS", "ok", [obs])

        # 1. SUMMARY_ONLY reports replay_available=False honestly
        sum_pkg = self.folder / "summary_pkg"
        export_research_package(self.ledger, q, sum_pkg, audience="public", package_mode="SUMMARY_ONLY",
                                repo_root=ROOT)
        sum_manifest = json.loads((sum_pkg / "manifest.json").read_bytes())
        self.assertIsNone(sum_manifest["code_revision"], "code_revision must be gated on unapproved public export")
        sum_replay = replay_research_package(sum_pkg)
        self.assertFalse(sum_replay["replay_available"])
        self.assertEqual(sum_replay["capability"], "SUMMARY_ONLY")

        # 2. CHECKSUM_VERIFIED_PACKAGE achieves SCORE_REPLAY_VERIFIED completely without the ledger DB!
        full_pkg = self.folder / "full_pkg"
        meta = export_research_package(self.ledger, q, full_pkg, audience="public",
                                       package_mode="CHECKSUM_VERIFIED_PACKAGE", approve_public_metadata=True,
                                       repo_root=ROOT)
        self.assertEqual(meta["capability"], "CHECKSUM_VERIFIED_PACKAGE")
        # Remove the ledger DB completely to prove DB-free replay!
        self.ledger.path.unlink()
        rep = replay_research_package(full_pkg, expected_manifest_sha256=meta["manifest_sha256"])
        self.assertTrue(rep["replay_available"])
        self.assertEqual(rep["capability"], "SCORE_REPLAY_VERIFIED")
        self.assertEqual(rep["observations_replayed"], 1)
        self.assertEqual(rep["assessments_reverified"], 1)
        self.assertFalse(rep["hmac_verified"])

        # 3. CLI replay-package succeeds with pinned manifest digest
        proc = subprocess.run([sys.executable, "-m", "ri", "discovery", "replay-package", str(full_pkg),
                               "--expected-manifest-sha256", meta["manifest_sha256"]],
                              cwd=ROOT, capture_output=True, text=True, check=False, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["capability"], "SCORE_REPLAY_VERIFIED")

        # 4. Wrong trusted manifest pin is rejected
        with self.assertRaisesRegex(RIError, "expected trusted digest"):
            verify_research_package(full_pkg, expected_manifest_sha256="0" * 64)

        # 5. Symlink inside package is rejected (when OS permits symlink creation)
        sym_target = self.folder / "outside.txt"
        sym_target.write_text("secret", encoding="utf-8")
        sym_link = full_pkg / "sneak_link"
        try:
            os.symlink(sym_target, sym_link)
        except OSError:
            pass
        else:
            with self.assertRaisesRegex(RIError, "symlink"):
                verify_research_package(full_pkg)
            sym_link.unlink()

    def test_f78_source_content_kind_and_v1_to_v5_migration_guards(self) -> None:
        q = self.ledger.question("F78 source provenance")
        lit = self.discovery.literature(q, LiteratureEvidence("https://example.org/p", "Ref", "F", "A"))
        snap = self.discovery.source_snapshot(q, lit, b"Synthetic fixture quote", content_kind="SYNTHETIC_FIXTURE")
        rec = next(r for r in self.discovery.records(q) if r["id"] == snap)
        self.assertEqual(rec["content_kind"], "SYNTHETIC_FIXTURE")
        self.assertEqual(rec["url_authenticity"], "SYNTHETIC_FIXTURE_NOT_PUBLISHED_SOURCE")
        with self.assertRaisesRegex(RIError, "synthetic fixture"):
            self.discovery.source_snapshot(q, lit, b"Fake", source_provenance="RETRIEVAL_RECEIPT_RECORDED",
                                           content_kind="SYNTHETIC_FIXTURE",
                                           retrieval={"retrieved_at": "2026-12-09", "tool": "x", "status": 200})

        # Future unknown schema version 99 is rejected; v4 -> v5 migration is idempotent
        with self.ledger.transaction() as db:
            db.execute("PRAGMA user_version = 4")
        self.campaigns.initialize()
        self.campaigns.initialize()
        with self.ledger.transaction(write=False) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
        with self.ledger.transaction() as db:
            db.execute("PRAGMA user_version = 99")
        with self.assertRaisesRegex(RIError, "unsupported"):
            self.ledger.status()


if __name__ == "__main__":
    unittest.main()
