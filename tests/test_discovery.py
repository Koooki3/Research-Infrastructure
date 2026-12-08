import tempfile
import unittest
from pathlib import Path

from ri.contracts import RIError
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
            study.literature(question, LiteratureEvidence("https://example.org/paper", "Source", "Fact", "Bound"))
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
            claim = study.claim(question, "operator", "Holds within tested samples", "Fixture only", [support], [])
            fields = ("session", "Correct", "Prior work", "Small effect", "Selection", "REVISE")
            with self.assertRaisesRegex(RIError, "separate reviewer identity"):
                study.review(question, claim, IndependentReview("operator", *fields))
            review = study.review(question, claim, IndependentReview("fresh reviewer", *fields))
            self.assertEqual(study.records(question)[-1]["id"], review)


if __name__ == "__main__":
    unittest.main()
