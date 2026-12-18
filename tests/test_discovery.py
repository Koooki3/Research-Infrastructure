import tempfile
import unittest
from pathlib import Path

from ri.contracts import RIError, canonical, from_json
from ri.discovery import Discovery, IndependentReview, LiteratureEvidence, ResearchPlan
from ri.ledger import Ledger


class DiscoveryTests(unittest.TestCase):
    def test_find_matches_records_and_checks_scope_and_integrity(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Ledger(Path(directory) / "lookup.sqlite")
            ledger.init("algorithm")
            question = ledger.question("Synthetic lookup question")
            other = ledger.question("Another synthetic question")
            discovery = Discovery(ledger)
            identifier = discovery._add(question, "observation", {"finding": "fixture"})
            self.assertEqual(discovery._find(question, identifier, "observation"),
                             discovery.records(question)[0])
            self.assertEqual(discovery._find(question, identifier, "observation")["qualification"],
                             "LEGACY_UNQUALIFIED")
            for scope, kind in ((other, "observation"), (question, "claim")):
                with self.assertRaisesRegex(RIError, "unknown"):
                    discovery._find(scope, identifier, kind)
            with ledger.transaction() as db:
                db.execute("INSERT INTO discovery_records VALUES (?, ?, ?, ?)",
                           ("invalid-id", question, "observation", '{"finding":"corrupt"}'))
            with self.assertRaisesRegex(RIError, "integrity"):
                discovery._find(question, "invalid-id", "observation")
            with self.assertRaisesRegex(RIError, "integrity"):
                discovery._find(question, identifier, "observation")

    def test_assess_reuses_verified_records_for_multiple_references(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Ledger(Path(directory) / "assess.sqlite")
            ledger.init("algorithm")
            question = ledger.question("Synthetic assessment")
            hypothesis = ledger.hypothesis(question, "Stable", "Sign change", "Selection")
            discovery = Discovery(ledger)
            plan = discovery.plan(question, ResearchPlan(hypothesis, "check", "sign", "pilot", .6, .9, 30))
            first = discovery.observe(question, "ORACLE_EVALUATED", "fixture-1", "First")
            second = discovery.observe(question, "ORACLE_EVALUATED", "fixture-2", "Second")
            assessment = discovery.assess(question, plan, "SUPPORTS", "Synthetic result", [second, first, first])
            record = discovery._find(question, assessment, "assessment")
            self.assertEqual(record["evidence"], sorted([first, second]))
            with ledger.transaction() as db:
                db.execute("INSERT INTO discovery_records VALUES (?, ?, ?, ?)",
                           ("invalid-id", question, "literature", '{"finding":"corrupt"}'))
            with self.assertRaisesRegex(RIError, "integrity"):
                discovery.assess(question, plan, "SUPPORTS", "Synthetic result", [first, second])

    def test_gaussian_drift_certificate_has_the_exact_normal_form(self):
        from ri.polynomial import check_identity

        fixture = Path(__file__).resolve().parents[1] / "evaluation" / "fixtures" / "gaussian-drift-identity.json"
        result = check_identity(from_json(fixture.read_bytes()))
        self.assertEqual(result["normal_form"], [[[0, 0, 2], -2], [[1, 0, 2], 2], [[1, 2, 2], 2]])

    def test_formal_identity_checks_expression_and_cannot_upgrade_prose(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Ledger(Path(directory) / "theory.sqlite")
            ledger.init("theory")
            question = ledger.question("Which drift identities can be checked exactly?")
            discovery = Discovery(ledger)
            x = "x"
            certificate = {"variables": [x], "lhs": ["diff", x, ["pow", ["add", x, 1], 2]],
                           "rhs": ["add", ["mul", 2, x], 2]}
            checked = discovery.verify_identity(question, certificate)
            self.assertEqual(checked, discovery.verify_identity(question, certificate))
            record = discovery.records(question)[-1]
            self.assertEqual(record["qualification"], "FORMALLY_VERIFIED")
            self.assertEqual(record["lhs"], certificate["lhs"])
            with self.assertRaisesRegex(RIError, "identity is false"):
                discovery.verify_identity(question, {**certificate, "rhs": ["add", ["mul", 2, x], 1]})
            with self.assertRaisesRegex(RIError, "polynomial exponent"):
                discovery.verify_identity(question, {**certificate, "lhs": ["pow", x, 9]})
            with self.assertRaisesRegex(RIError, "requires variables, lhs and rhs"):
                discovery.verify_identity(question, {**certificate, "theorem": "Unrelated prose"})
            deep = x
            for _ in range(17):
                deep = ["add", deep]
            with self.assertRaisesRegex(RIError, "expression budget"):
                discovery.verify_identity(question, {**certificate, "lhs": deep})
            with self.assertRaisesRegex(RIError, "unknown research evidence provenance"):
                discovery.observe(question, "FORMALLY_VERIFIED", checked, "An unrelated scientific claim")
            self.assertEqual(len(discovery.records(question)), 1)
            discovery.observe(question, "FORMAL_DERIVATION", checked, "Legacy unchecked derivation")
            translated = discovery.records(question)[-1]
            self.assertEqual((translated["provenance"], translated["qualification"]),
                             ("ANALYTIC_DERIVATION", "SELF_REPORTED"))

    def test_plans_link_claims_and_require_separate_review_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Ledger(Path(directory) / "study.sqlite")
            ledger.init("algorithm")
            question = ledger.question("Which hypothesis explains the behavior?")
            hypothesis = ledger.hypothesis(question, "Stable results", "A sign change", "Selection bias")
            study = Discovery(ledger)
            source = study.literature(question, LiteratureEvidence("https://example.org/paper", "Source", "Fact", "Bound"))
            snapshot = study.source_snapshot(question, source, b"A source sentence and its qualifier.")
            with self.assertRaisesRegex(RIError, "does not contain"):
                study.compare_source(question, snapshot, "absent claim", "p. 2", "Outside scope")
            study.compare_source(question, snapshot, "source sentence", "p. 1", "Fixture scope only")
            expensive = study.plan(question, ResearchPlan(hypothesis, "full benchmark", "different observed sign",
                                                           "validation", .9, .9, 800))
            cheap = study.plan(question, ResearchPlan(hypothesis, "check a counterexample", "possible sign change",
                                                       "counterexample", .6, .9, 30))
            self.assertEqual(study.next_plan(question, 1000)["id"], cheap)
            with self.assertRaisesRegex(RIError, "unknown research evidence"):
                study.observe(question, "AUTHENTICATED_EXECUTION", "made up", "forged receipt")
            evidence = study.observe(question, "ORACLE_EVALUATED", "fixture", "Independent toy reference")
            support = study.assess(question, cheap, "SUPPORTS", "Predicted sign", [evidence])
            self.assertEqual(study.next_plan(question, 1000)["id"], expensive)
            claim = study.claim(question, "operator", "Holds within tested samples", "Fixture only", [support], [],
                                author_session="source-session")
            self.assertEqual(study.records(question)[-1].get("qualification"), "PROVISIONAL")
            fields = ("session", "Correct", "Prior work", "Small effect", "Selection", "REVISE")
            with self.assertRaisesRegex(RIError, "separate reviewer identity"):
                study.review(question, claim, IndependentReview("operator", *fields))
            review = study.review(question, claim, IndependentReview("fresh reviewer", *fields))
            self.assertEqual(study.records(question)[-1]["id"], review)
            request, packet = study.review_packet(question, claim, {"fixture": True})
            answer = {"correctness": "uncertain", "novelty": "unknown", "significance": "bounded",
                      "alternatives": "selection", "reproducibility": "available", "publication_readiness": "low",
                      "disposition": "REVISE", "nonce": packet["nonce"]}

            def trace(session: str, reply: dict) -> bytes:
                events = [{"type": "thread.started", "thread_id": session},
                          {"type": "item.completed", "item": {"type": "agent_message", "text": canonical(reply)}},
                          {"type": "turn.completed"}]
                return "\n".join(map(canonical, events)).encode()

            with self.assertRaisesRegex(RIError, "author session"):
                study.record_review_trace(question, request, packet, trace("source-session", answer))
            with self.assertRaisesRegex(RIError, "does not bind"):
                study.record_review_trace(question, request, packet, trace("review-session", {**answer, "nonce": "old"}))
            checked = study.record_review_trace(question, request, packet, trace("review-session", answer))
            self.assertEqual(study.records(question)[-1]["id"], checked)
            with self.assertRaisesRegex(RIError, "already consumed"):
                study.record_review_trace(question, request, packet, trace("new-session", answer))


if __name__ == "__main__":
    unittest.main()
