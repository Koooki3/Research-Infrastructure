"""Regression tests for RI v0.5.3+ independent review findings F86 and F87."""
from __future__ import annotations

import json
import secrets
import tempfile
import time
import unittest
from pathlib import Path

from ri import agent_api
from ri.campaign import Campaigns, DataPurpose, Sensitivity
from ri.campaign_runner import execute
from ri.contracts import MetricContract, Protocol, RIError, canonical, digest
from ri.discovery import Discovery, EmpiricalProposition, LiteratureEvidence, ResearchPlan, ValidationContract
from ri.ledger import Ledger
from ri.report import export_research_package, replay_research_package

TOY_EVALUATOR = b"def score(config, dataset, seed):\n    return float(config['v']) + 0.0 * seed\n"


class TestF86AndF87MinimalClosure(unittest.TestCase):
    def _build_verified_question(self, root: Path) -> tuple[Ledger, Campaigns, Discovery, bytes, str, str, str, str]:
        key = secrets.token_bytes(32)
        ledger = Ledger(root / "ledger.sqlite3")
        ledger.init("algorithm")
        campaigns = Campaigns(ledger)
        discovery = Discovery(ledger)
        q = ledger.question("Does v=0.1 beat v=1.0 on a synthetic 2-seed scalar?")
        campaigns.set_question_visibility(q, key, Sensitivity.PUBLIC, reason="f86-f87 test")
        h = ledger.hypothesis(q, "v=0.1 reduces loss", "v=0.1 >= v=1.0", "equal")
        mc = MetricContract("loss", "scalar", "min", "min_paired_signed_effect")
        ds = canonical({"toy": 1}).encode()
        sp = campaigns.register_split(
            key, family="toy", split_name="s1", dataset=ds, seeds=(1, 2),
            sample_ids=("a", "b"), generator=digest(TOY_EVALUATOR), sealed=False, exposure_mode="OPEN_REPLAY",
        )
        cid = campaigns.create(
            h, Protocol((1, 2), "min", 0.1, -0.1, 1, 30, 30),
            evaluator=TOY_EVALUATOR, dataset=ds, initial=canonical({"v": 1.0}).encode(),
            key=key, budget_ms=120_000, deadline=int(time.time()) + 3600,
            sensitivity=Sensitivity.PUBLIC, data_purpose=DataPurpose.SEARCH, metric=mc, split_id=sp,
        )
        brief = agent_api.public_brief(ledger, cid)
        val = ValidationContract("loss", 0.1, -0.1, unit="scalar", direction="min", aggregation="min_paired_signed_effect")
        ip = agent_api.propose_plan(ledger, q, ResearchPlan(h, "test", "loss", "pilot", 0.9, 0.9, 60_000), validation=val)
        ic = agent_api.propose_candidate(
            ledger, cid, canonical({"v": 0.1}).encode(), "test",
            expected=brief["incumbent"], expected_revision=brief["incumbent_revision"],
        )
        pid = campaigns.accept_agent_proposal(ip["id"], key, reason="ok", public_note="ok")["accepted_id"]
        tid = campaigns.accept_agent_proposal(ic["id"], key, reason="ok", public_note="ok")["accepted_id"]
        discovery.bind_trial(q, pid, tid)
        res = execute(campaigns, tid, "f86-f87", key, digest(TOY_EVALUATOR))
        oid = discovery.observe_run(q, tid, res["run"], key, "obs")
        aid = discovery.assess(q, pid, "SUPPORTS", "ok", [oid])
        campaigns.publish_public_feedback(tid, res["run"], key)
        prop = discovery.proposition(q, EmpiricalProposition(
            h, "loss", "scalar", "min", "min_paired_signed_effect", "all_tested_paired_seeds",
            digest(canonical({"v": 1.0}).encode()), digest(canonical({"v": 0.1}).encode()), (sp,), 0.1, ("toy",),
        ), [aid], [])
        return ledger, campaigns, discovery, key, q, h, aid, prop

    def test_f86_bound_proposition_does_not_certify_free_prose(self) -> None:
        """F86: Binding a valid proposition never marks unreviewed prose as scientifically_uncontested."""
        with tempfile.TemporaryDirectory() as td:
            ledger, _c, discovery, _key, q, _h, aid, prop = self._build_verified_question(Path(td))
            c_acc = discovery.claim(q, "a", "v=0.1 reduced loss on seeds 1-2.", "toy", [aid], [], proposition=prop)
            c_wild = discovery.claim(
                q, "a", "Universal optimality on ALL VLAs and robots forever.", "all VLAs", [aid], [], proposition=prop,
            )
            states = discovery.claim_states(q)
            for cid in (c_acc, c_wild):
                st = states[cid]
                self.assertTrue(st["proposition_evidence_uncontested"])
                self.assertFalse(st["scientifically_uncontested"])
                self.assertFalse(st["narrative_reviewed"])
                self.assertEqual(st["narrative_qualification"], "UNREVIEWED_PROSE")
                self.assertEqual(st["qualification_scope"], "PROPOSITION_EVIDENCE_ONLY_PROSE_UNREVIEWED")

            proj = discovery.export_bundle(q, audience="public", public_only=True)
            for item in proj["active_claims"]:
                lc = item["lifecycle"]
                self.assertTrue(lc["proposition_evidence_uncontested"])
                self.assertFalse(lc["scientifically_uncontested"])
                self.assertFalse(lc["narrative_reviewed"])
                self.assertEqual(lc["narrative_qualification"], "UNREVIEWED_PROSE")

            pkg_dir = Path(td) / "pkg_f86"
            export_research_package(
                ledger, q, pkg_dir, audience="public", public_only=True,
                package_mode="CHECKSUM_VERIFIED_PACKAGE", approve_public_metadata=True,
            )
            md = (pkg_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("Proposition evidence uncontested: `True`", md)
            self.assertIn("[prose unreviewed]", md)
            self.assertNotIn("Scientifically uncontested: `True`", md)

    def test_f87_replay_bidirectional_completeness_redaction_and_coverage(self) -> None:
        """F87: Replay rejects deleted bundle entries, checks visible subset under redaction, and reports coverage."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ledger, _c, discovery, _key, q, _h, aid, prop = self._build_verified_question(root)
            c1 = discovery.claim(q, "a", "claim 1", "toy", [aid], [], proposition=prop)
            c2 = discovery.claim(q, "a", "claim 2", "toy", [aid], [], proposition=prop)

            # 1. Normal unredacted public package: full verified coverage for replay/projection, not_checked for exec/hmac
            pkg_ok = root / "pkg_ok"
            exp_ok = export_research_package(
                ledger, q, pkg_ok, audience="public", public_only=True,
                package_mode="CHECKSUM_VERIFIED_PACKAGE", approve_public_metadata=True,
            )
            rep_ok = replay_research_package(pkg_ok, expected_manifest_sha256=exp_ok["manifest_sha256"])
            self.assertEqual(rep_ok["capability"], "SCORE_REPLAY_VERIFIED")
            cov = rep_ok["verification_coverage"]
            self.assertEqual(cov["score_replay"], "verified")
            self.assertEqual(cov["bound_assessments"], "verified")
            self.assertEqual(cov["proposition_qualifications"], "verified")
            self.assertEqual(cov["state_projection"], "verified")
            self.assertEqual(cov["redacted_or_omitted"], "verified")
            self.assertEqual(cov["evaluator_execution"], "not_checked")
            self.assertEqual(cov["hmac_root"], "not_checked")

            # 2. Deleting a claim from bundle & recomputing internal bundle_sha256 MUST fail replay!
            mf_path = pkg_ok / "manifest.json"
            mf = json.loads(mf_path.read_text(encoding="utf-8"))
            mf["bundle"]["active_claims"] = [c for c in mf["bundle"]["active_claims"] if c["id"] != c2]
            mf["bundle_sha256"] = digest(canonical(mf["bundle"]).encode())
            mf_path.write_text(json.dumps(mf, indent=2, sort_keys=True), encoding="utf-8")
            with self.assertRaisesRegex(RIError, "claim set disagrees"):
                replay_research_package(pkg_ok)

            # 3. Adding ONE unrelated private source_snapshot -> redacted_private_records == 1
            lit = discovery.literature(q, LiteratureEvidence("https://example.org", "Ref", "abs", "rel"))
            discovery.source_snapshot(q, lit, b"private note", content_kind="ANALYTIC_DERIVATION")
            pkg_red = root / "pkg_redacted"
            exp_red = export_research_package(
                ledger, q, pkg_red, audience="public", public_only=True,
                package_mode="CHECKSUM_VERIFIED_PACKAGE", approve_public_metadata=True,
            )
            rep_red = replay_research_package(pkg_red, expected_manifest_sha256=exp_red["manifest_sha256"])
            self.assertEqual(rep_red["capability"], "SCORE_REPLAY_VERIFIED")
            cov_r = rep_red["verification_coverage"]
            self.assertEqual(cov_r["score_replay"], "verified")
            self.assertEqual(cov_r["state_projection"], "partial")
            self.assertEqual(cov_r["proposition_qualifications"], "partial")
            self.assertEqual(cov_r["redacted_or_omitted"], "partial")

            # 4. Tampering with a visible claim's status under redaction MUST still be caught!
            mf_r_path = pkg_red / "manifest.json"
            mf_r = json.loads(mf_r_path.read_text(encoding="utf-8"))
            for item in mf_r["bundle"]["active_claims"]:
                if item["id"] == c1:
                    item["lifecycle"]["current_evidence_status"] = "FAKE_TAMPERED_STATUS"
            mf_r["bundle_sha256"] = digest(canonical(mf_r["bundle"]).encode())
            mf_r_path.write_text(json.dumps(mf_r, indent=2, sort_keys=True), encoding="utf-8")
            with self.assertRaisesRegex(RIError, "invalid lifecycle or evidence status"):
                replay_research_package(pkg_red)

    def test_f88_replay_canonical_fields_duplicate_props_and_narrative_bounds(self) -> None:
        """F88: Replay verifies canonical shared fields, rejects duplicate propositions and false prose review flags."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ledger, _c, discovery, _key, q, _h, aid, prop = self._build_verified_question(root)
            discovery.claim(q, "a", "Original bounded claim", "toy", [aid], [], proposition=prop)
            pkg = root / "pkg_f88"
            export_research_package(
                ledger, q, pkg, audience="public", public_only=True,
                package_mode="CHECKSUM_VERIFIED_PACKAGE", approve_public_metadata=True,
            )
            mf_path = pkg / "manifest.json"
            orig = json.loads(mf_path.read_text(encoding="utf-8"))

            def write_tampered(mutator) -> None:
                cand = json.loads(json.dumps(orig))
                mutator(cand)
                cand["bundle_sha256"] = digest(canonical(cand["bundle"]).encode())
                mf_path.write_text(json.dumps(cand, indent=2, sort_keys=True), encoding="utf-8")

            # 1. Tampered claim statement/scope
            write_tampered(lambda m: m["bundle"]["active_claims"][0].update(statement="TAMPERED", scope="ALL"))
            with self.assertRaisesRegex(RIError, "claim fields disagree"):
                replay_research_package(pkg)

            # 2. Tampered proposition threshold
            write_tampered(lambda m: m["bundle"]["propositions"][0].update(min_effect=999.0))
            with self.assertRaisesRegex(RIError, "proposition fields disagree"):
                replay_research_package(pkg)

            # 3. Duplicate proposition ID
            write_tampered(lambda m: m["bundle"]["propositions"].append(dict(m["bundle"]["propositions"][0])))
            with self.assertRaisesRegex(RIError, "duplicate proposition"):
                replay_research_package(pkg)

            # 4. Falsely marking unreviewed prose as reviewed or scientifically uncontested
            write_tampered(lambda m: m["bundle"]["active_claims"][0]["lifecycle"].update(narrative_reviewed=True))
            with self.assertRaisesRegex(RIError, "falsely marks unreviewed prose as reviewed"):
                replay_research_package(pkg)

            write_tampered(lambda m: m["bundle"]["active_claims"][0]["lifecycle"].update(scientifically_uncontested=True))
            with self.assertRaisesRegex(RIError, "falsely marks unreviewed prose as scientifically_uncontested"):
                replay_research_package(pkg)

            # 5. Legacy package compatibility (optional v0.5.4 fields omitted still replays cleanly)
            def strip_v054_optional(m) -> None:
                lc = m["bundle"]["active_claims"][0]["lifecycle"]
                for k in ("narrative_reviewed", "qualification_scope", "proposition_evidence_uncontested"):
                    lc.pop(k, None)
            write_tampered(strip_v054_optional)
            rep_legacy = replay_research_package(pkg)
            self.assertEqual(rep_legacy["capability"], "SCORE_REPLAY_VERIFIED")


if __name__ == "__main__":
    unittest.main()
