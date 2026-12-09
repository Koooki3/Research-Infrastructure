import tempfile
import unittest
from pathlib import Path

from ri.contracts import RIError, canonical
from ri.discovery import Discovery, IndependentReview, LiteratureEvidence, ResearchPlan
from ri.ledger import Ledger


class DiscoveryTests(unittest.TestCase):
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
