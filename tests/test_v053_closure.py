"""Closure tests for RI v0.5.3 expert review findings (F80-F84)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from ri.campaign import Campaigns, Sensitivity
from ri.campaign_runner import execute
from ri.contracts import MetricContract, Protocol, RIError, digest, identity
from ri.discovery import Discovery, EmpiricalProposition, ResearchPlan, ValidationContract
from ri.ledger import Ledger
from ri.report import export_research_package, replay_research_package

ROOT = Path(__file__).resolve().parents[1]


class V053ClosureTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.now = 1000
        self.ledger = Ledger(self.folder / "v053.sqlite3", lambda: self.now)
        self.ledger.init("algorithm")
        self.campaigns = Campaigns(self.ledger)
        self.discovery = Discovery(self.ledger)
        self.key_a = bytes(range(32))
        self.key_b = bytes(range(32, 64))
        self.ev = b"def score(config, dataset, seed): return config['v'] + seed\n"
        self.metric = MetricContract("score", "pts", "max")

    def test_f80_analytic_generalized_spectral_bridge_and_commuting_drift(self) -> None:
        sys.path.insert(0, str(ROOT / "examples"))
        import noncommuting_flow_study as ncf

        checks = ncf.verify_noncommuting_reference_checks()
        self.assertEqual(checks["scientific_classification"],
                         "NONCOMMUTING_ENDPOINT_COVARIANCES_COMMUTING_DRIFT_GENERALIZED_SPECTRAL_BRIDGE")
        self.assertGreater(checks["commutator_frobenius_norm"], 1.0)
        self.assertLess(checks["max_normalized_drift_commutator_3seeds"], 1e-11)
        self.assertLess(checks["max_analytic_vs_rk4_256_cov_diff_3seeds"], 1e-6)
        self.assertEqual(checks["correlated_2d_noncommuting_drift_diag"], [0.1875, -0.1875])

    def test_f81_single_question_authority_blocks_second_key_campaign_hijack(self) -> None:
        q = self.ledger.question("F81 authority consistency")
        self.campaigns.set_question_visibility(q, self.key_a, Sensitivity.PUBLIC)
        h1 = self.ledger.hypothesis(q, "P1", "F1", "A1")
        h2 = self.ledger.hypothesis(q, "P2", "F2", "A2")
        self.campaigns.create(h1, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=self.ev,
                              dataset=b'{"a":1}', initial=b'{"v":0}', key=self.key_a,
                              budget_ms=6000, deadline=2000, metric=self.metric)
        # Second key B CANNOT create a campaign on another hypothesis H2 under key A's question!
        with self.assertRaisesRegex(RIError, "authority"):
            self.campaigns.create(h2, Protocol((3, 4), "max", 1, -1, 1, 4, 2), evaluator=self.ev,
                                  dataset=b'{"b":2}', initial=b'{"v":0}', key=self.key_b,
                                  budget_ms=6000, deadline=2000, metric=self.metric)
        # Key A retains clean revocation authority
        rev = self.campaigns.set_question_visibility(q, self.key_a, Sensitivity.PRIVATE, reason="revoked")
        self.assertEqual(rev["visibility"], "PRIVATE")

    def test_f82_unbound_prose_never_escalates_and_metric_contract_unit_distinguished(self) -> None:
        q = self.ledger.question("F82 prose and unit contract")
        h = self.ledger.hypothesis(q, "P", "F", "A")
        m_pts = MetricContract("score", "pts", "max")
        m_sec = MetricContract("score", "seconds", "max")  # same metric name, DIFFERENT unit!
        ev_neg = b"def score(config, dataset, seed): return -config['v'] + seed # neg\n"
        c1 = self.campaigns.create(h, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=self.ev,
                                   dataset=b'{"u":"pts"}', initial=b'{"v":0}', key=self.key_a,
                                   budget_ms=6000, deadline=2000, metric=m_pts)
        c2 = self.campaigns.create(h, Protocol((3, 4), "max", 1, -1, 1, 4, 2), evaluator=ev_neg,
                                   dataset=b'{"u":"sec"}', initial=b'{"v":0}', key=self.key_a,
                                   budget_ms=6000, deadline=2000, metric=m_sec)
        t1 = self.campaigns.propose(c1, b'{"v":4}', "r", expected=digest(b'{"v":0}'), expected_revision=0)
        p1 = self.discovery.plan(q, ResearchPlan(h, "t1", "d", "pilot", 0.5, 0.5, 2000),
                                 validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
        self.discovery.bind_trial(q, p1, t1)
        r1 = execute(self.campaigns, t1, "op", self.key_a, digest(self.ev))
        a1 = self.discovery.assess(q, p1, "SUPPORTS", "ok",
                                   [self.discovery.observe_run(q, t1, r1["run"], self.key_a, "ok")])

        # Unbound prose claim MUST NOT get PROTOCOL_SUPPORTED or scientifically_uncontested=True!
        prose = self.discovery.claim(q, "op", "Grand universal prose claim", "Everywhere", [a1], [])
        pst = self.discovery.claim_states(q)[prose]
        self.assertEqual(pst["lifecycle"], "ACTIVE")
        self.assertEqual(pst["current_evidence_status"], "UNBOUND_PROSE_OBSERVED")
        self.assertFalse(pst["scientifically_uncontested"])

        # Same metric name ("score") with DIFFERENT unit ("seconds") is DIFFERENT_METRIC_CONTRACT, not direct!
        t2 = self.campaigns.propose(c2, b'{"v":4}', "r2", expected=digest(b'{"v":0}'), expected_revision=0)
        p2 = self.discovery.plan(q, ResearchPlan(h, "t2", "d", "pilot", 0.5, 0.5, 2000),
                                 validation=ValidationContract("score", 2, -2, unit="seconds", direction="max"))
        self.discovery.bind_trial(q, p2, t2)
        r2 = execute(self.campaigns, t2, "op", self.key_a, digest(ev_neg))
        a2 = self.discovery.assess(q, p2, "OPPOSES", "diff unit",
                                   [self.discovery.observe_run(q, t2, r2["run"], self.key_a, "bad")])
        prop = self.discovery.proposition(q, EmpiricalProposition(
            h, "score", "pts", "max", "min_paired_signed_effect", "all_tested_paired_seeds",
            digest(b'{"v":0}'), digest(b'{"v":4}'), (digest(b'{"u":"pts"}'),), 2.0, ("pts_scope",),
        ), [a1], [])
        pstate = self.discovery.proposition_states(q)[prop]
        self.assertEqual(pstate["current_evidence_status"], "PROTOCOL_SUPPORTED")
        self.assertEqual(pstate["related_hypothesis_oppositions"][0]["id"], a2)
        self.assertEqual(pstate["related_hypothesis_oppositions"][0]["reason"], "DIFFERENT_METRIC_CONTRACT")

    def test_f83_replay_rejects_empty_package_mismatched_binding_and_decision_drift(self) -> None:
        # 1. Empty package (0 observations) MUST NOT claim SCORE_REPLAY_VERIFIED!
        q_empty = self.ledger.question("F83 empty")
        self.campaigns.set_question_visibility(q_empty, self.key_a, Sensitivity.PUBLIC)
        pkg_empty = self.folder / "empty_pkg"
        export_research_package(self.ledger, q_empty, pkg_empty, audience="public",
                                package_mode="CHECKSUM_VERIFIED_PACKAGE")
        rep_empty = replay_research_package(pkg_empty)
        self.assertFalse(rep_empty["replay_available"])
        self.assertEqual(rep_empty["capability"], "CHECKSUM_VERIFIED_PACKAGE_NO_OBSERVATIONS")

        # 2. Tampered package swapping bound observation to a different trial is rejected!
        q = self.ledger.question("F83 binding check")
        self.campaigns.set_question_visibility(q, self.key_a, Sensitivity.PUBLIC)
        h = self.ledger.hypothesis(q, "P", "F", "A")
        c = self.campaigns.create(h, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=self.ev,
                                  dataset=b'{"x":83}', initial=b'{"v":0}', key=self.key_a,
                                  budget_ms=12_000, deadline=2000, sensitivity=Sensitivity.PUBLIC,
                                  metric=self.metric)
        t1 = self.campaigns.propose(c, b'{"v":4}', "r1", expected=digest(b'{"v":0}'), expected_revision=0)
        p1 = self.discovery.plan(q, ResearchPlan(h, "p1", "d", "pilot", 0.5, 0.5, 2000),
                                 validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
        self.discovery.bind_trial(q, p1, t1)
        r1 = execute(self.campaigns, t1, "op", self.key_a, digest(self.ev))
        o1 = self.discovery.observe_run(q, t1, r1["run"], self.key_a, "o1")
        self.discovery.assess(q, p1, "SUPPORTS", "ok1", [o1])

        t2 = self.campaigns.propose(c, b'{"v":8}', "r2", expected=digest(b'{"v":4}'), expected_revision=1)
        p2 = self.discovery.plan(q, ResearchPlan(h, "p2", "d", "pilot", 0.5, 0.5, 2000),
                                 validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
        self.discovery.bind_trial(q, p2, t2)
        r2 = execute(self.campaigns, t2, "op", self.key_a, digest(self.ev))
        o2 = self.discovery.observe_run(q, t2, r2["run"], self.key_a, "o2")
        self.discovery.assess(q, p2, "SUPPORTS", "ok2", [o2])

        pkg = self.folder / "swap_pkg"
        export_research_package(self.ledger, q, pkg, audience="public", package_mode="CHECKSUM_VERIFIED_PACKAGE")
        # Rewrite manifest+records consistently so assessment for p2 points to o1 (wrong trial!)
        recs = json.loads((pkg / "records.json").read_bytes())
        for rec in recs:
            if rec["kind"] == "assessment" and rec["plan"] == p2:
                rec["evidence"] = [o1]
                payload = {k: v for k, v in rec.items() if k not in {"id", "kind"}}
                rec["id"] = identity(["discovery-v1", q, "assessment", payload])
        rec_bytes = json.dumps(recs, indent=2, sort_keys=True).encode("utf-8")
        (pkg / "records.json").write_bytes(rec_bytes)
        manifest = json.loads((pkg / "manifest.json").read_bytes())
        manifest["files"]["records.json"] = digest(rec_bytes)
        (pkg / "manifest.json").write_bytes(json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8"))
        with self.assertRaisesRegex(RIError, "trial disagrees"):
            replay_research_package(pkg)

    def test_f84_public_projection_excludes_claim_embedding_private_unaddressed_opposition(self) -> None:
        q = self.ledger.question("F84 implicit nested ref")
        self.campaigns.set_question_visibility(q, self.key_a, Sensitivity.PUBLIC)
        h = self.ledger.hypothesis(q, "P", "F", "A")
        ev_pub = b"def score(config, dataset, seed): return config['v'] + seed # pub84\n"
        ev_priv = b"def score(config, dataset, seed): return -config['v'] + seed # priv84\n"
        c_pub = self.campaigns.create(h, Protocol((1, 2), "max", 1, -1, 1, 4, 2), evaluator=ev_pub,
                                      dataset=b'{"p":84}', initial=b'{"v":0}', key=self.key_a,
                                      budget_ms=6000, deadline=2000, sensitivity=Sensitivity.PUBLIC,
                                      metric=self.metric)
        # Distinct initial bytes so c_pub remains PUBLIC!
        c_priv = self.campaigns.create(h, Protocol((3, 4), "max", 1, -1, 1, 4, 2), evaluator=ev_priv,
                                       dataset=b'{"s":84}', initial=b'{"v":1}', key=self.key_a,
                                       budget_ms=6000, deadline=2000, sensitivity=Sensitivity.PRIVATE,
                                       metric=self.metric)
        tp = self.campaigns.propose(c_pub, b'{"v":4}', "p", expected=digest(b'{"v":0}'), expected_revision=0)
        pp = self.discovery.plan(q, ResearchPlan(h, "pub", "d", "pilot", 0.5, 0.5, 2000),
                                 validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
        self.discovery.bind_trial(q, pp, tp)
        rp = execute(self.campaigns, tp, "op", self.key_a, digest(ev_pub))
        ap = self.discovery.assess(q, pp, "SUPPORTS", "ok",
                                   [self.discovery.observe_run(q, tp, rp["run"], self.key_a, "ok")])

        ts = self.campaigns.propose(c_priv, b'{"v":5}', "s", expected=digest(b'{"v":1}'), expected_revision=0)
        ps = self.discovery.plan(q, ResearchPlan(h, "priv", "d", "counterexample", 0.5, 0.5, 2000),
                                 validation=ValidationContract("score", 2, -2, unit="pts", direction="max"))
        self.discovery.bind_trial(q, ps, ts)
        rs = execute(self.campaigns, ts, "op", self.key_a, digest(ev_priv))
        a_priv = self.discovery.assess(q, ps, "OPPOSES", "CANARY_SECRET_OPP",
                                       [self.discovery.observe_run(q, ts, rs["run"], self.key_a, "bad")])

        # Claim created AFTER private opposition embeds a_priv inside raw unaddressed_oppositions!
        self.discovery.claim(q, "op", "Pub claim after priv opp", "Scope", [ap], [])
        pkg = self.folder / "pub84_pkg"
        export_research_package(self.ledger, q, pkg, audience="public", public_only=True,
                                package_mode="CHECKSUM_VERIFIED_PACKAGE")
        dumped = ((pkg / "manifest.json").read_text(encoding="utf-8")
                  + (pkg / "records.json").read_text(encoding="utf-8")
                  + (pkg / "report.md").read_text(encoding="utf-8"))
        self.assertNotIn(a_priv, dumped)
        self.assertNotIn("CANARY_SECRET_OPP", dumped)


if __name__ == "__main__":
    unittest.main()
