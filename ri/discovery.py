"""Evidence-linked research decisions without a resident Agent or model dependency."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlsplit

from .contracts import RIError, canonical, from_json, identity, integer, number
from .campaign import Campaigns
from .ledger import Ledger, required


@dataclass(frozen=True)
class LiteratureEvidence:
    source: str
    citation: str
    finding: str
    applicability: str


@dataclass(frozen=True)
class ResearchPlan:
    hypothesis: str
    task: str
    discriminator: str
    fidelity: str
    expected_information: float
    research_value: float
    cost_ms: int


@dataclass(frozen=True)
class IndependentReview:
    reviewer: str
    session_receipt: str
    correctness: str
    novelty: str
    significance: str
    alternatives: str
    disposition: str


class Discovery:
    def __init__(self, ledger: Ledger):
        self.ledger = ledger
        with ledger.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS discovery_records (
                id TEXT PRIMARY KEY, question TEXT NOT NULL REFERENCES questions,
                kind TEXT NOT NULL, payload TEXT NOT NULL)""")
            for operation in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS discovery_{operation} BEFORE {operation}
                    ON discovery_records BEGIN SELECT RAISE(ABORT, 'append-only discovery'); END""")

    def records(self, question: str) -> list[dict[str, Any]]:
        with self.ledger.transaction(write=False) as db:
            entries = []
            for row in db.execute("SELECT id, kind, payload FROM discovery_records WHERE question=? ORDER BY rowid",
                                  (question,)):
                payload = from_json(row["payload"])
                if identity(["discovery-v1", question, row["kind"], payload]) != row["id"]:
                    raise RIError("discovery record integrity check failed")
                entries.append({"id": row["id"], "kind": row["kind"], **payload})
            return entries

    def literature(self, question: str, record: LiteratureEvidence) -> str:
        url = urlsplit(record.source)
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            raise RIError("literature evidence requires an attributable HTTPS source")
        return self._add(question, "literature", {field: required(value) for field, value in asdict(record).items()})

    def plan(self, question: str, record: ResearchPlan) -> str:
        self._hypothesis(question, record.hypothesis)
        if record.fidelity not in {"theory", "counterexample", "pilot", "validation", "holdout"}:
            raise RIError("unknown experiment fidelity")
        information, value = number(record.expected_information), number(record.research_value)
        if not 0 < information <= 1 or not 0 < value <= 1:
            raise RIError("normalized research value and expected information must be in (0, 1]")
        integer(record.cost_ms, 1, 86_400_000)
        return self._add(question, "plan", {**asdict(record), "task": required(record.task),
                                            "discriminator": required(record.discriminator)})

    def next_plan(self, question: str, remaining_ms: int) -> dict[str, Any] | None:
        records = self.records(question)
        completed = {row.get("plan") for row in records if row["kind"] == "assessment"}
        ready = [row for row in records if row["kind"] == "plan" and row["id"] not in completed
                 and row["cost_ms"] <= remaining_ms]
        return max(ready, default=None, key=lambda row: (
            row["expected_information"] * row["research_value"] / row["cost_ms"], row["id"]))

    def assess(self, question: str, plan: str, verdict: str, analysis: str, evidence: list[str]) -> str:
        entry = self._find(question, plan, "plan")
        if verdict not in {"SUPPORTS", "OPPOSES", "INCONCLUSIVE", "INVALID"} or not evidence:
            raise RIError("assessment requires a verdict and evidence references")
        for ref in evidence:
            self._find(question, ref, "observation")
        return self._add(question, "assessment", {"plan": plan, "hypothesis": entry["hypothesis"],
                    "verdict": verdict, "analysis": required(analysis), "evidence": sorted(set(evidence))})

    def observe(self, question: str, provenance: str, locator: str, description: str) -> str:
        if provenance not in {"FORMAL_DERIVATION", "ORACLE_EVALUATED"}:
            raise RIError("unknown research evidence provenance")
        return self._add(question, "observation", {"provenance": provenance, "locator": required(locator),
                                                    "description": required(description)})

    def observe_run(self, question: str, trial: str, run: str, key: bytes, description: str) -> str:
        with self.ledger.transaction(write=False) as db:
            source = db.execute("""SELECT h.question FROM hypotheses h JOIN campaigns c ON c.hypothesis=h.id
                JOIN campaign_proposals p ON p.campaign=c.id WHERE p.id=?""", (trial,)).fetchone()
        if source is None or source["question"] != question:
            raise RIError("run must belong to the same research question")
        evidence = Campaigns(self.ledger).evidence(trial, run, key)
        return self._add(question, "observation", {"provenance": evidence["provenance"],
                         "locator": evidence["receipt"], "trial": trial, "run": run,
                         "description": required(description)})

    def claim(self, question: str, author: str, statement: str, scope: str,
              supports: list[str], opposes: list[str]) -> str:
        if not supports or set(supports) & set(opposes):
            raise RIError("claim requires non-overlapping evidence references and positive support")
        for identifier, verdict in [(item, "SUPPORTS") for item in supports] + [(item, "OPPOSES") for item in opposes]:
            if self._find(question, identifier, "assessment")["verdict"] != verdict:
                raise RIError("claim reference contradicts its evidence role")
        return self._add(question, "claim", {"author": required(author), "statement": required(statement),
                    "scope": required(scope), "supports": sorted(set(supports)), "opposes": sorted(set(opposes))})

    def review(self, question: str, claim: str, record: IndependentReview) -> str:
        source = self._find(question, claim, "claim")
        values = {field: required(value) for field, value in asdict(record).items()}
        if source["author"] == values["reviewer"] or values["disposition"] not in {"ACCEPT", "REVISE", "REJECT"}:
            raise RIError("review needs a separate reviewer identity and valid disposition")
        return self._add(question, "review", {"claim": claim, **values})

    def _hypothesis(self, question: str, hypothesis: str) -> None:
        with self.ledger.transaction(write=False) as db:
            if not db.execute("SELECT 1 FROM hypotheses WHERE id=? AND question=?", (hypothesis, question)).fetchone():
                raise RIError("plan must reference a hypothesis for the same question")

    def _find(self, question: str, identifier: str, kind: str) -> dict[str, Any]:
        for item in self.records(question):
            if item["id"] == identifier and item["kind"] == kind:
                return item
        raise RIError(f"unknown {kind} for this research question")

    def _add(self, question: str, kind: str, payload: dict[str, Any]) -> str:
        identifier = identity(["discovery-v1", question, kind, payload])
        with self.ledger.transaction() as db:
            db.execute("INSERT INTO discovery_records VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                       (identifier, question, kind, canonical(payload)))
        return identifier
