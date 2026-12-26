"""Executable invariant proofs, counterexample regressions, and O(N) equivalence checks."""
from __future__ import annotations

import json
import random
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from ri import agent_api
from ri.campaign import Campaigns, DataPurpose, Sensitivity
from ri.campaign_runner import execute
from ri.contracts import MetricContract, Protocol, RIError, canonical, digest, from_json, integer, number
from ri.discovery import Discovery, EmpiricalProposition, LiteratureEvidence, ResearchPlan, ValidationContract
from ri.ledger import Ledger
from ri.report import export_research_package, replay_research_package

TOY = b"def score(config, dataset, seed):\n    return float(config['v']) + 0.0 * seed\n"
LIFECYCLE_ORDER = {"ACTIVE": 0, "CONTESTED": 1, "SUPERSEDED": 2}
EVIDENCE_ORDER = {"PROVISIONAL": 0, "UNBOUND_PROSE_OBSERVED": 1, "PROTOCOL_SUPPORTED": 2, "CONTESTED": 3}


class TestFormalInvariantsAndCounterexamples(unittest.TestCase):
    def _build_package(self, root: Path) -> tuple[Path, dict[str, Any]]:
        key = secrets.token_bytes(32)
        ledger = Ledger(root / "inv.sqlite3")
        ledger.init("algorithm")
        c = Campaigns(ledger)
        d = Discovery(ledger)
        q = ledger.question("Invariant probe question")
        c.set_question_visibility(q, key, Sensitivity.PUBLIC, reason="inv")
        h = ledger.hypothesis(q, "pred", "fals", "alt")
        mc = MetricContract("loss", "scalar", "min", "min_paired_signed_effect")
        ds = canonical({"t": 1}).encode()
        sp = c.register_split(
            key, family="t", split_name="s", dataset=ds, seeds=(1, 2),
            sample_ids=("a", "b"), generator=digest(TOY), sealed=False, exposure_mode="OPEN_REPLAY",
        )
        cid = c.create(
            h, Protocol((1, 2), "min", 0.1, -0.1, 1, 30, 30), evaluator=TOY, dataset=ds,
            initial=canonical({"v": 1.0}).encode(), key=key, budget_ms=120_000,
            deadline=int(time.time()) + 3600, sensitivity=Sensitivity.PUBLIC,
            data_purpose=DataPurpose.SEARCH, metric=mc, split_id=sp,
        )
        val = ValidationContract("loss", 0.1, -0.1, unit="scalar", direction="min", aggregation="min_paired_signed_effect")
        brief = agent_api.public_brief(ledger, cid)
        ip = agent_api.propose_plan(ledger, q, ResearchPlan(h, "t", "loss", "pilot", 0.9, 0.9, 60_000), validation=val)
        ic = agent_api.propose_candidate(
            ledger, cid, canonical({"v": 0.1}).encode(), "t",
            expected=brief["incumbent"], expected_revision=brief["incumbent_revision"],
        )
        pid = c.accept_agent_proposal(ip["id"], key, reason="ok", public_note="ok")["accepted_id"]
        tid = c.accept_agent_proposal(ic["id"], key, reason="ok", public_note="ok")["accepted_id"]
        d.bind_trial(q, pid, tid)
        res = execute(c, tid, "w", key, digest(TOY))
        oid = d.observe_run(q, tid, res["run"], key, "obs")
        aid = d.assess(q, pid, "SUPPORTS", "ok", [oid])
        c.publish_public_feedback(tid, res["run"], key)

        brief2 = agent_api.public_brief(ledger, cid)
        ip2 = agent_api.propose_plan(ledger, q, ResearchPlan(h, "t2", "loss", "pilot", 0.9, 0.9, 60_000), validation=val)
        ic2 = agent_api.propose_candidate(
            ledger, cid, canonical({"v": 2.0}).encode(), "t2",
            expected=brief2["incumbent"], expected_revision=brief2["incumbent_revision"],
        )
        pid2 = c.accept_agent_proposal(ip2["id"], key, reason="ok", public_note="ok")["accepted_id"]
        tid2 = c.accept_agent_proposal(ic2["id"], key, reason="ok", public_note="ok")["accepted_id"]
        d.bind_trial(q, pid2, tid2)
        res2 = execute(c, tid2, "w", key, digest(TOY))
        oid2 = d.observe_run(q, tid2, res2["run"], key, "obs2")
        aid2 = d.assess(q, pid2, "OPPOSES", "opp", [oid2])

        prop = d.proposition(q, EmpiricalProposition(
            h, "loss", "scalar", "min", "min_paired_signed_effect", "all_tested_paired_seeds",
            digest(canonical({"v": 1.0}).encode()), digest(canonical({"v": 0.1}).encode()), (sp,), 0.1, ("toy",),
        ), [aid], [])
        clm = d.claim(q, "a", "Bounded claim", "toy", [aid], [], proposition=prop)
        d.counterexample(q, clm, aid2, "toy-edge-1")
        d.counterexample(q, clm, aid2, "toy-edge-2")
        d.literature(q, LiteratureEvidence("https://example.org/p", "Paper", "abs", "rel"))
        d.verify_identity(q, {"variables": ["x"], "lhs": ["add", "x", 0], "rhs": "x"})

        pkg = root / "pkg"
        export_research_package(
            ledger, q, pkg, audience="public", public_only=True,
            package_mode="CHECKSUM_VERIFIED_PACKAGE", approve_public_metadata=True,
        )
        orig = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
        return pkg, orig

    def test_i1_strict_bool_narrative_fields_reject_truthy_int_and_str(self) -> None:
        """Counterexample I1: reject JSON int 1, string 'true', and non-dict lifecycle without silent coercion."""
        with tempfile.TemporaryDirectory() as td:
            pkg, orig = self._build_package(Path(td))
            mf_path = pkg / "manifest.json"
            bucket = "contested_claims"

            def tamper_and_replay(mutator: Any) -> None:
                cand = json.loads(json.dumps(orig))
                mutator(cand)
                cand["bundle_sha256"] = digest(canonical(cand["bundle"]).encode())
                mf_path.write_text(json.dumps(cand, indent=2, sort_keys=True), encoding="utf-8")
                with self.assertRaises(RIError):
                    replay_research_package(pkg)

            tamper_and_replay(lambda m: m["bundle"][bucket][0]["lifecycle"].update(narrative_reviewed=1))
            tamper_and_replay(lambda m: m["bundle"][bucket][0]["lifecycle"].update(scientifically_uncontested=1))
            tamper_and_replay(lambda m: m["bundle"][bucket][0]["lifecycle"].update(narrative_reviewed="true"))
            tamper_and_replay(lambda m: m["bundle"][bucket][0]["lifecycle"].update(proposition_evidence_uncontested=1))
            tamper_and_replay(lambda m: m["bundle"][bucket][0].update(lifecycle="not-a-dict"))

    def test_i2_bundle_counterexamples_identities_literature_and_metadata_verified(self) -> None:
        """Counterexample I2 + ablation failure-mode checks: verify bundle lists, metadata, types, and order invariance."""
        with tempfile.TemporaryDirectory() as td:
            pkg, orig = self._build_package(Path(td))
            mf_path = pkg / "manifest.json"

            # Recurring ablation J2 check: reordered bundle counterexamples must remain valid (order-independent multiset).
            reordered = json.loads(json.dumps(orig))
            reordered["bundle"]["counterexamples"] = list(reversed(reordered["bundle"]["counterexamples"]))
            reordered["bundle_sha256"] = digest(canonical(reordered["bundle"]).encode())
            mf_path.write_text(json.dumps(reordered, indent=2, sort_keys=True), encoding="utf-8")
            self.assertEqual(replay_research_package(pkg)["capability"], "SCORE_REPLAY_VERIFIED")

            def tamper_and_replay(mutator: Any) -> None:
                cand = json.loads(json.dumps(orig))
                mutator(cand)
                cand["bundle_sha256"] = digest(canonical(cand["bundle"]).encode())
                mf_path.write_text(json.dumps(cand, indent=2, sort_keys=True), encoding="utf-8")
                with self.assertRaises(RIError):
                    replay_research_package(pkg)

            tamper_and_replay(lambda m: m["bundle"].update(counterexamples=[]))
            tamper_and_replay(lambda m: m["bundle"]["counterexamples"][0].update(scope="TAMPERED"))
            tamper_and_replay(lambda m: m["bundle"].update(counterexamples="not-a-list"))
            tamper_and_replay(lambda m: m["bundle"].update(counterexamples=["not-a-dict"]))
            tamper_and_replay(lambda m: m["bundle"]["literature"][0].update(title="FAKE"))
            tamper_and_replay(lambda m: m["bundle"]["formal_identities"][0].update(lhs="y"))
            tamper_and_replay(lambda m: m["bundle"].update(question="WRONG_Q"))
            tamper_and_replay(lambda m: m["bundle"].update(redacted_private_records=99))
            tamper_and_replay(lambda m: m["bundle"].update(redacted_private_records=False))
            for value in (False, "0", 0.5, -1):
                with self.subTest(redactions=value):
                    tamper_and_replay(lambda m: m.update(redacted_private_records=value))
            tamper_and_replay(lambda m: m.update(schema=2.0))
            tamper_and_replay(lambda m: m["bundle"]["propositions"][0]["current_state"].update(
                stale_due_to_new_oppositions=0))
            tamper_and_replay(lambda m: m["bundle"].update(propositions=[None]))
            tamper_and_replay(lambda m: m.update(omitted_assets=False))

            records = pkg / "records.json"
            rows = from_json(records.read_bytes())
            rows.append(next(r for r in rows if r["kind"] == "observation"))
            records.write_bytes(canonical(rows).encode())
            tamper_and_replay(lambda m: m["files"].update({"records.json": digest(records.read_bytes())}))

    def test_i3_monotonicity_under_random_redaction(self) -> None:
        """Formal Property I3: Redacting private oppositions/counterexamples/revisions is monotone on status lattice."""
        rng = random.Random(2026)
        for trial in range(25):
            recs: list[dict[str, Any]] = []
            # Build random discovery graph with supports, oppositions, propositions, claims, counterexamples, revisions
            for i in range(4):
                recs.append({
                    "id": f"sup_{i}", "kind": "assessment", "hypothesis": "h1",
                    "verdict": "SUPPORTS", "qualification": "PROTOCOL_VERIFIED",
                })
            opp_ids = []
            for i in range(rng.randint(1, 5)):
                oid = f"opp_{i}"
                opp_ids.append(oid)
                recs.append({
                    "id": oid, "kind": "assessment", "hypothesis": "h1",
                    "verdict": "OPPOSES", "qualification": "PROTOCOL_VERIFIED", "binding": f"b_{i}",
                })
                recs.append({
                    "id": f"b_{i}", "kind": "trial_binding",
                    "metric_contract": {"name": "loss", "unit": "scalar", "direction": "min",
                                        "aggregation": "min_paired_signed_effect"},
                    "inputs": {"baseline": "b0", "candidate": f"c_{rng.randint(0, 2)}"},
                })
            for i in range(3):
                recs.append({
                    "id": f"prop_{i}", "kind": "proposition", "hypothesis": "h1",
                    "metric": "loss", "unit": "scalar", "direction": "min",
                    "aggregation": "min_paired_signed_effect", "baseline": "b0",
                    "candidate": f"c_{i}", "qualification": "PROTOCOL_SUPPORTED",
                    "supports": ["sup_0"], "opposes": [],
                })
                recs.append({
                    "id": f"clm_{i}", "kind": "claim", "author": "a", "statement": f"s_{i}",
                    "scope": f"sc_{i}", "supports": ["sup_0"], "opposes": [],
                    "qualification": "BOUND_INTERPRETATION", "proposition": f"prop_{i}",
                    "proposition_qualification": "PROTOCOL_SUPPORTED",
                })
            for i in range(rng.randint(0, 3)):
                recs.append({
                    "id": f"ce_{i}", "kind": "counterexample", "claim": f"clm_{rng.randint(0, 2)}",
                    "assessment": opp_ids[0], "scope": "s",
                })
            if rng.random() < 0.6:
                recs.append({
                    "id": f"rev_{trial}", "kind": "claim_revision", "original": "clm_0", "revised": "clm_1",
                    "counterexample": "ce_0", "resolved_counterexamples": ["ce_0"],
                })

            full_p = Discovery._proposition_states_from_records(recs)
            full_c = Discovery._claim_states_from_records(recs)

            # Redact random subset of oppositions/counterexamples/revisions (keeping claim & proposition records)
            vis = [
                r for r in recs
                if r["kind"] in {"claim", "proposition", "trial_binding"}
                or (r["kind"] == "assessment" and r["verdict"] == "SUPPORTS")
                or rng.random() < 0.5
            ]
            vis_p = Discovery._proposition_states_from_records(vis)
            vis_c = Discovery._claim_states_from_records(vis)

            for pid, vp in vis_p.items():
                fp = full_p[pid]
                if vp["current_evidence_status"] == "CONTESTED":
                    self.assertEqual(fp["current_evidence_status"], "CONTESTED")
            for cid, vc in vis_c.items():
                fc = full_c[cid]
                self.assertLessEqual(LIFECYCLE_ORDER[vc["status"]], LIFECYCLE_ORDER[fc["status"]])
                if vc["current_evidence_status"] == "CONTESTED":
                    self.assertEqual(fc["current_evidence_status"], "CONTESTED")
                if not vc["proposition_evidence_uncontested"]:
                    self.assertFalse(fc["proposition_evidence_uncontested"])

    def test_i4_i5_indexed_opposition_partition_and_bfs_equivalence(self) -> None:
        """Formal Properties I4 & I5: O(N) indexed opposition partition == O(N^2) ref & BFS == Kleene fixed point."""
        rng = random.Random(42)
        recs: list[dict[str, Any]] = []
        for h in ("h1", "h2"):
            for i in range(15):
                oid = f"opp_{h}_{i}"
                has_bind = rng.random() < 0.7
                recs.append({
                    "id": oid, "kind": "assessment", "hypothesis": h,
                    "verdict": "OPPOSES", "qualification": "PROTOCOL_VERIFIED",
                    "binding": f"b_{h}_{i}" if has_bind else None,
                })
                if has_bind:
                    recs.append({
                        "id": f"b_{h}_{i}", "kind": "trial_binding",
                        "metric_contract": {
                            "name": rng.choice(["loss", "acc"]), "unit": rng.choice(["scalar", "pct"]),
                            "direction": "min", "aggregation": "min_paired_signed_effect",
                        },
                        "inputs": {"baseline": "b0", "candidate": rng.choice(["c0", "c1"])},
                    })
        by_id, opps_by_hyp = Discovery._index_verified_oppositions(recs)
        mc = {"name": "loss", "unit": "scalar", "direction": "min", "aggregation": "min_paired_signed_effect"}
        for h in ("h1", "h2"):
            d_ref, r_ref, u_ref = Discovery._classify_oppositions(recs, h, metric_contract=mc, baseline="b0", candidate="c0")
            d_opt, r_opt, u_opt = Discovery._classify_oppositions(
                recs, h, metric_contract=mc, baseline="b0", candidate="c0",
                by_id=by_id, opp_records=opps_by_hyp.get(h, []),
            )
            self.assertEqual((d_ref, r_ref, u_ref), (d_opt, r_opt, u_opt))
            # Partition proof: direct disjoint from related, union == all verified oppositions for h, unresolved <= direct
            rel_ids = {item["id"] for item in r_opt}
            self.assertTrue(set(d_opt).isdisjoint(rel_ids))
            self.assertEqual(set(d_opt) | rel_ids, {r["id"] for r in opps_by_hyp[h]})
            self.assertTrue(set(u_opt).issubset(set(d_opt)))

        # I4: BFS least fixed point equivalence on 20 random directed graphs (including cycles)
        for _ in range(20):
            nodes = [f"n_{i}" for i in range(20)]
            edges = {u: [v for v in nodes if rng.random() < 0.15] for u in nodes}
            seeds = {u for u in nodes if rng.random() < 0.15}
            # Reference Kleene iteration
            kleene = set(seeds)
            changed = True
            while changed:
                changed = False
                for u in nodes:
                    if u not in kleene and any(v in kleene for v in edges[u]):
                        kleene.add(u)
                        changed = True
            # Reverse-edge BFS
            rev: dict[str, list[str]] = {}
            for u, vs in edges.items():
                for v in vs:
                    rev.setdefault(v, []).append(u)
            bfs = set(seeds)
            q = list(bfs)
            while q:
                curr = q.pop()
                for dep in rev.get(curr, ()):
                    if dep not in bfs:
                        bfs.add(dep)
                        q.append(dep)
            self.assertEqual(bfs, kleene)
            # Zero transitive references from surviving nodes into excluded set
            for u in set(nodes) - bfs:
                self.assertTrue(all(v not in bfs for v in edges[u]))

    def test_i6_canonical_and_scalar_contracts(self) -> None:
        """Formal Property I6: canonical rejects NaN/Inf; from_json rejects duplicate keys; bool never coerced to int."""
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                canonical({"x": bad})
            with self.assertRaises(RIError):
                number(bad)
        with self.assertRaises(RIError):
            from_json('{"a": 1, "a": 2}')
        with self.assertRaises(RIError):
            from_json('{"x": NaN}')
        with self.assertRaises(RIError):
            integer(True, 0, 10)
        with self.assertRaises(RIError):
            number(True)


if __name__ == "__main__":
    unittest.main()
