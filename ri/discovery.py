"""Evidence-linked research decisions without a resident Agent or model dependency."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import secrets
import sqlite3
from typing import Any
from urllib.parse import urlsplit

from .contracts import RIError, canonical, digest, from_json, identity, integer, number
from .campaign import Campaigns, SearchRunChanged, Sensitivity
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
class ValidationContract:
    metric: str
    support_at_least: float
    oppose_at_most: float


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
        Campaigns(ledger).initialize()
        with ledger.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS discovery_records (
                id TEXT PRIMARY KEY, question TEXT NOT NULL REFERENCES questions,
                kind TEXT NOT NULL, payload TEXT NOT NULL)""")
            for operation in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS discovery_{operation} BEFORE {operation}
                    ON discovery_records BEGIN SELECT RAISE(ABORT, 'append-only discovery'); END""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS discovery_review_packet_once
                ON discovery_records(json_extract(payload,'$.packet')) WHERE kind='verified_review'""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS discovery_reviewer_session_once
                ON discovery_records(json_extract(payload,'$.session')) WHERE kind='verified_review'""")

    def records(self, question: str) -> list[dict[str, Any]]:
        with self.ledger.transaction(write=False) as db:
            entries = []
            for row in db.execute("SELECT id, kind, payload FROM discovery_records WHERE question=? ORDER BY rowid",
                                  (question,)):
                payload = from_json(row["payload"])
                if identity(["discovery-v1", question, row["kind"], payload]) != row["id"]:
                    raise RIError("discovery record integrity check failed")
                if row["kind"] in {"observation", "assessment", "claim", "review"}:
                    payload.setdefault("qualification", "LEGACY_UNQUALIFIED")
                entries.append({"id": row["id"], "kind": row["kind"], **payload})
            return entries

    def literature(self, question: str, record: LiteratureEvidence) -> str:
        url = urlsplit(record.source)
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            raise RIError("literature evidence requires an attributable HTTPS source")
        return self._add(question, "literature", {"stage": "DISCOVERED", **{
            field: required(value) for field, value in asdict(record).items()}})

    def source_snapshot(self, question: str, literature: str, content: bytes) -> str:
        source = self._find(question, literature, "literature")
        if not content.strip():
            raise RIError("retrieved source content is empty")
        with self.ledger.transaction() as db:
            artifact = self._private_asset(db, content)
            payload = {"literature": literature, "source": source["source"], "artifact": artifact, "stage": "RETRIEVED"}
            return self._write_record(db, question, "source_snapshot", payload, (literature, artifact))

    def compare_source(self, question: str, snapshot: str, excerpt: str, locator: str, comparison: str) -> str:
        source = self._find(question, snapshot, "source_snapshot")
        excerpt = required(excerpt)
        with self.ledger.transaction(write=False) as db:
            content = self.ledger._read(db, source["artifact"])
        if excerpt.encode() not in content:
            raise RIError("source snapshot does not contain the cited excerpt")
        checked = self._add(question, "source_check", {"snapshot": snapshot, "stage": "SOURCE_CHECKED",
                            "excerpt_sha256": digest(excerpt.encode()), "locator": required(locator)}, (snapshot,))
        return self._add(question, "source_comparison", {"source_check": checked, "stage": "COMPARED",
                                                          "comparison": required(comparison)}, (checked,))

    def plan(self, question: str, record: ResearchPlan, *, validation: ValidationContract | None = None) -> str:
        self._hypothesis(question, record.hypothesis)
        if record.fidelity not in {"theory", "counterexample", "pilot", "validation", "holdout"}:
            raise RIError("unknown experiment fidelity")
        information, value = number(record.expected_information), number(record.research_value)
        if not 0 < information <= 1 or not 0 < value <= 1:
            raise RIError("normalized research value and expected information must be in (0, 1]")
        integer(record.cost_ms, 1, 86_400_000)
        payload = {**asdict(record), "task": required(record.task), "discriminator": required(record.discriminator)}
        if validation is not None:
            support, oppose = number(validation.support_at_least), number(validation.oppose_at_most)
            if oppose >= support or record.fidelity == "theory":
                raise RIError("run validation requires distinct opposed and supporting effect thresholds")
            payload["validation"] = {"metric": required(validation.metric), "support_at_least": support,
                                     "oppose_at_most": oppose}
        return self._add(question, "plan", payload)

    def bind_trial(self, question: str, plan: str, trial: str) -> str:
        entry = self._find(question, plan, "plan")
        if not entry.get("validation"):
            raise RIError("plan has no frozen validation contract")
        campaigns = Campaigns(self.ledger)
        inputs = campaigns.inputs(trial)
        with self.ledger.transaction() as db:
            campaign = campaigns._get_campaign(db, inputs.campaign)
            if campaign["hypothesis"] != entry["hypothesis"]:
                raise RIError("trial hypothesis does not match the research plan")
            purposes = {"pilot": "SEARCH", "validation": "VALIDATION", "holdout": "FINAL_HOLDOUT"}
            purpose = campaigns._data_purpose(db, inputs.campaign)
            if entry["fidelity"] != "counterexample" and purpose != purposes.get(entry["fidelity"]):
                raise RIError("trial purpose does not match the research plan")
            if entry["fidelity"] == "counterexample" and purpose == "FINAL_HOLDOUT":
                raise RIError("use a holdout plan for final evaluation")
            payload = {"plan": plan, "trial": trial, "hypothesis": entry["hypothesis"],
                       "campaign": inputs.campaign, "inputs": inputs.hashes, "purpose": purpose,
                       "validation": entry["validation"]}
            identifier = identity(["discovery-v1", question, "trial_binding", payload])
            existing = db.execute("""SELECT id FROM discovery_records WHERE question=? AND kind='trial_binding'
                AND (json_extract(payload,'$.plan')=? OR json_extract(payload,'$.trial')=?)""",
                                  (question, plan, trial)).fetchall()
            if existing:
                if len(existing) == 1 and existing[0]["id"] == identifier:
                    return identifier
                raise RIError("research plan or trial already has a frozen binding")
            if db.execute("""SELECT 1 FROM discovery_records WHERE question=?
                AND kind IN ('plan_retirement','assessment') AND json_extract(payload,'$.plan')=?""",
                          (question, plan)).fetchone():
                raise RIError("research plan has already been retired or assessed")
            if entry["cost_ms"] < inputs.protocol.timeout_seconds * 1000:
                raise RIError("research plan cost must cover the frozen attempt reservation")
            if db.execute("SELECT 1 FROM campaign_runs WHERE trial=?", (trial,)).fetchone():
                raise RIError("trial must be bound before execution")
            assets = tuple(inputs.hashes[field] for field in ("evaluator", "dataset", "baseline", "candidate"))
            return self._write_record(db, question, "trial_binding", payload, (plan, *assets))

    def next_plan(self, question: str, remaining_ms: int, *, bound: bool = False) -> dict[str, Any] | None:
        ready = [row for row in self.plan_states(question) if row["state"] == ("BOUND" if bound else "PENDING")
                 and row["cost_ms"] <= remaining_ms]
        return max(ready, default=None, key=lambda row: (
            row["expected_information"] * row["research_value"] / row["cost_ms"], row["id"]))

    def plan_states(self, question: str) -> list[dict[str, Any]]:
        records = self.records(question)
        completed = {row["plan"]: row for row in records if row["kind"] == "assessment"
                     and (row.get("qualification") in {"PROTOCOL_VERIFIED", "EXECUTION_INVALID"}
                          or not row.get("binding"))}
        bindings = {row["plan"]: row for row in records if row["kind"] == "trial_binding"}
        retired = {row["plan"] for row in records if row["kind"] == "plan_retirement"}
        states = []
        with self.ledger.transaction(write=False) as db:
            for plan in (row for row in records if row["kind"] == "plan"):
                identifier = plan["id"]
                binding = bindings.get(identifier)
                current = {**plan, "state": "PENDING"}
                if identifier in completed:
                    current.update(state="ASSESSED", assessment=completed[identifier]["id"])
                elif identifier in retired:
                    current["state"] = "RETIRED"
                elif binding is not None:
                    run = db.execute("""SELECT r.id, r.generation, r.expires, s.disposition,
                        COALESCE(s.receipt, l.receipt) AS receipt FROM campaign_runs r
                        LEFT JOIN campaign_settlements s ON s.run=r.id
                        LEFT JOIN campaign_late_receipts l ON l.run=r.id WHERE r.trial=? AND r.mode='search'
                        ORDER BY r.generation DESC
                        LIMIT 1""", (binding["trial"],)).fetchone()
                    current.update(state="BOUND", trial=binding["trial"])
                    if run is not None:
                        state = "AWAITING_ASSESSMENT"
                        if run["disposition"] is None:
                            state = "RUNNING" if run["expires"] > self.ledger.clock() else "RECOVERY_REQUIRED"
                        elif run["disposition"] in {"EXPIRED", "RETRYABLE"}:
                            state = "RECOVERY_REQUIRED"
                        current.update(state=state, run=run["id"], run_generation=run["generation"],
                                       has_receipt=run["receipt"] is not None)
                states.append(current)
        return states

    def retire_plan(self, question: str, plan: str, evidence: str, reason: str) -> str:
        entry = self._find(question, plan, "plan")
        opposition = self._find(question, evidence, "assessment")
        if (opposition["hypothesis"] != entry["hypothesis"] or opposition["verdict"] != "OPPOSES"
                or opposition["qualification"] != "PROTOCOL_VERIFIED"):
            raise RIError("retirement requires qualified opposition to the plan hypothesis")
        payload = {"plan": plan, "assessment": evidence, "reason": required(reason)}
        with self.ledger.transaction() as db:
            if db.execute("""SELECT 1 FROM discovery_records b JOIN campaign_runs r
                ON r.trial=json_extract(b.payload,'$.trial') LEFT JOIN campaign_settlements s ON s.run=r.id
                WHERE b.question=? AND b.kind='trial_binding' AND json_extract(b.payload,'$.plan')=?
                AND s.run IS NULL AND r.expires>?""", (question, plan, self.ledger.clock())).fetchone():
                raise RIError("cannot retire a research plan with a live attempt")
            return self._write_record(db, question, "plan_retirement", payload, (plan, evidence))

    def advance(self, question: str, plan: str, worker: str, key: bytes, evaluator_digest: str,
                *, retry_expired: bool = False) -> dict[str, Any]:
        """Advance one operator-approved plan using only its existing campaign lease."""
        from .campaign_runner import execute, recover

        state = next((entry for entry in self.plan_states(question) if entry["id"] == plan), None)
        if state is None or state["state"] in {"PENDING", "RETIRED"}:
            raise RIError("research plan must have an active trial binding")
        if state["state"] == "ASSESSED":
            return state
        campaigns = Campaigns(self.ledger)
        trial = state["trial"]
        if campaigns.inputs(trial).hashes["evaluator"] != evaluator_digest:
            raise RIError("explicit trusted evaluator digest does not match the campaign")
        try:
            if state["state"] == "BOUND":
                result = execute(campaigns, trial, worker, key, evaluator_digest, expected_search_generation=0)
            else:
                run = state["run"]
                result = (campaigns.evidence(trial, run, key) if state["has_receipt"]
                          else recover(campaigns, run, key))
                retryable = {"PENDING_RUN_JOURNAL", "PARTIAL_AUTHENTICATED_SAMPLES", "LATE_EVIDENCE_ONLY", "RETRYABLE"}
                if retry_expired and state["state"] == "RECOVERY_REQUIRED" and result["disposition"] in retryable:
                    result = execute(campaigns, trial, worker, key, evaluator_digest,
                                     expected_search_generation=state["run_generation"])
        except SearchRunChanged:
            return next(entry for entry in self.plan_states(question) if entry["id"] == plan)
        if result["disposition"] in {"PENDING_RUN_JOURNAL", "PARTIAL_AUTHENTICATED_SAMPLES", "RETRYABLE"}:
            return {**result, "plan": plan, "trial": trial, "state": "RECOVERY_REQUIRED"
                    if result["disposition"] == "RETRYABLE" else state["state"]}
        observation_id = self.observe_run(question, trial, result["run"], key, "Authenticated campaign result")
        observation = self._find(question, observation_id, "observation")
        if result["disposition"] == "LATE_EVIDENCE_ONLY":
            return {**result, "plan": plan, "trial": trial, "state": "RECOVERY_REQUIRED", "observation": observation_id}
        return {**result, "plan": plan, "trial": trial, "state": "AWAITING_ASSESSMENT", "observation": observation_id,
                "scientific_verdict": _scientific_verdict(state["validation"], observation)}

    def assess(self, question: str, plan: str, verdict: str, analysis: str, evidence: list[str]) -> str:
        entry = self._find(question, plan, "plan")
        if verdict not in {"SUPPORTS", "OPPOSES", "INCONCLUSIVE", "INVALID"} or not evidence:
            raise RIError("assessment requires a verdict and evidence references")
        observations = [self._find(question, ref, "observation") for ref in sorted(set(evidence))]
        qualification = "PROVISIONAL"
        binding = next((record for record in self.records(question)
                        if record["kind"] == "trial_binding" and record["plan"] == plan), None)
        verified = [item for item in observations if item["qualification"] == "RECEIPT_VERIFIED"]
        if binding is not None:
            if len(verified) != 1 or verified[0]["trial"] != binding["trial"]:
                raise RIError("assessment requires the exact preregistered trial receipt")
            expected = _scientific_verdict(binding["validation"], verified[0])
            if verdict != expected:
                raise RIError(f"frozen scientific validation yields {expected}")
            qualification = "EXECUTION_INVALID" if expected == "INVALID" else "PROTOCOL_VERIFIED"
        dependencies = (plan, *evidence) if binding is None else (plan, binding["id"], *evidence)
        payload = {"plan": plan, "hypothesis": entry["hypothesis"], "verdict": verdict, "analysis": required(analysis),
                   "evidence": sorted(set(evidence)), "qualification": qualification,
                   "binding": None if binding is None else binding["id"]}
        with self.ledger.transaction() as db:
            current_binding = db.execute("""SELECT id FROM discovery_records WHERE question=? AND kind='trial_binding'
                AND json_extract(payload,'$.plan')=?""", (question, plan)).fetchone()
            if (current_binding["id"] if current_binding is not None else None) != payload["binding"]:
                raise RIError("plan acquired a trial binding; refresh its assessment evidence")
            if binding is not None:
                latest = db.execute("""SELECT r.id, s.disposition FROM campaign_runs r
                    LEFT JOIN campaign_settlements s ON s.run=r.id WHERE r.trial=? AND r.mode='search'
                    ORDER BY r.generation DESC LIMIT 1""", (binding["trial"],)).fetchone()
                run = db.execute("SELECT id, original FROM campaign_runs WHERE id=? AND trial=?",
                                 (verified[0]["run"], binding["trial"])).fetchone()
                if (latest is None or latest["disposition"] in {None, "EXPIRED", "RETRYABLE"} or run is None
                        or (run["original"] or run["id"]) != latest["id"]
                        or (run["original"] is not None and verified[0]["disposition"] != "REPRODUCED")):
                    raise RIError("assessment requires the terminal search receipt or its matched reproduction")
            return self._write_record(db, question, "assessment", payload, dependencies)

    def observe(self, question: str, provenance: str, locator: str, description: str) -> str:
        if provenance not in {"FORMAL_DERIVATION", "ANALYTIC_DERIVATION", "ORACLE_EVALUATED"}:
            raise RIError("unknown research evidence provenance")
        source = "ANALYTIC_DERIVATION" if provenance == "FORMAL_DERIVATION" else provenance
        return self._add(question, "observation", {"provenance": source, "locator": required(locator),
                                                    "description": required(description),
                                                    "qualification": "SELF_REPORTED"})

    def verify_identity(self, question: str, certificate: object) -> str:
        from pathlib import Path

        from . import polynomial

        checked = polynomial.check_identity(certificate)
        checker = digest(Path(polynomial.__file__).read_bytes().replace(b"\r\n", b"\n"))
        return self._add(question, "formal_identity", {**checked, "checker": "integer-polynomial-v1",
                         "checker_sha256": checker, "certificate_sha256": identity(certificate),
                         "qualification": "FORMALLY_VERIFIED"})

    def observe_run(self, question: str, trial: str, run: str, key: bytes, description: str) -> str:
        with self.ledger.transaction(write=False) as db:
            source = db.execute("""SELECT h.question FROM hypotheses h JOIN campaigns c ON c.hypothesis=h.id
                JOIN campaign_proposals p ON p.campaign=c.id WHERE p.id=?""", (trial,)).fetchone()
        if source is None or source["question"] != question:
            raise RIError("run must belong to the same research question")
        campaigns = Campaigns(self.ledger)
        evidence = campaigns.evidence(trial, run, key)
        feedback = campaigns.research_feedback(trial, run, key)
        return self._add(question, "observation", {"provenance": evidence["provenance"],
                         "locator": evidence["receipt"], "trial": trial, "run": run,
                         "qualification": "RECEIPT_VERIFIED", "signed_effect": feedback["signed_effect"],
                         "disposition": evidence["disposition"],
                         "description": required(description)}, (evidence["receipt"],))

    def claim(self, question: str, author: str, statement: str, scope: str,
              supports: list[str], opposes: list[str], *, assumptions: tuple[str, ...] = (),
              open_questions: tuple[str, ...] = (), author_session: str | None = None) -> str:
        if not supports or set(supports) & set(opposes):
            raise RIError("claim requires non-overlapping evidence references and positive support")
        assessments = []
        for identifier, verdict in [(item, "SUPPORTS") for item in supports] + [(item, "OPPOSES") for item in opposes]:
            record = self._find(question, identifier, "assessment")
            if record["verdict"] != verdict:
                raise RIError("claim reference contradicts its evidence role")
            assessments.append(record)
        qualified = (len({item["hypothesis"] for item in assessments}) == 1
                     and all(item["qualification"] == "PROTOCOL_VERIFIED" for item in assessments))
        reproduction = []
        observations = {record["id"]: record for record in self.records(question) if record["kind"] == "observation"}
        for identifier in sorted({ref for result in assessments for ref in result["evidence"]}):
            evidence = observations[identifier]
            if evidence["qualification"] == "RECEIPT_VERIFIED":
                reproduction.append({field: evidence[field] for field in ("trial", "run", "locator")})
        return self._add(question, "claim", {"author": required(author), "statement": required(statement),
                    "scope": required(scope), "supports": sorted(set(supports)), "opposes": sorted(set(opposes)),
                    "assumptions": [required(item) for item in assumptions],
                    "open_questions": [required(item) for item in open_questions], "author_session": author_session,
                    "reproduction": reproduction,
                    "qualification": "PROTOCOL_SUPPORTED" if qualified else "PROVISIONAL"}, (*supports, *opposes))

    def review(self, question: str, claim: str, record: IndependentReview) -> str:
        source = self._find(question, claim, "claim")
        values = {field: required(value) for field, value in asdict(record).items()}
        if source["author"] == values["reviewer"] or values["disposition"] not in {"ACCEPT", "REVISE", "REJECT"}:
            raise RIError("review needs a separate reviewer identity and valid disposition")
        return self._add(question, "review", {"claim": claim, "qualification": "SELF_REPORTED", **values}, (claim,))

    def review_packet(self, question: str, claim: str, material: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        source = self._find(question, claim, "claim")
        packet = {"nonce": secrets.token_hex(24), "statement": source["statement"], "scope": source["scope"],
                  "assumptions": source.get("assumptions", []), "material": material}
        request = self._add(question, "review_packet", {"claim": claim, "packet_sha256": identity(packet),
                                                        "nonce": packet["nonce"]}, (claim,))
        return request, packet

    def record_review_trace(self, question: str, request: str, packet: dict[str, Any], trace: bytes) -> str:
        pending = self._find(question, request, "review_packet")
        if identity(packet) != pending["packet_sha256"]:
            raise RIError("review packet differs from the frozen request")
        source = self._find(question, pending["claim"], "claim")
        events = [from_json(line) for line in trace.splitlines()]
        if not events or events[0].get("type") != "thread.started" or events[-1].get("type") != "turn.completed":
            raise RIError("review requires a complete separate native session trace")
        if sum(event.get("type") == "thread.started" for event in events) != 1:
            raise RIError("review trace contains multiple sessions")
        if sum(event.get("type") == "turn.completed" for event in events) != 1:
            raise RIError("review trace contains multiple turns")
        session = required(events[0].get("thread_id", ""))
        if session == source.get("author_session"):
            raise RIError("author session cannot independently review its own claim")
        trace_items = [event["item"] for event in events if event.get("type", "").startswith("item.")]
        items = [event["item"] for event in events if event.get("type") == "item.completed"]
        messages = [item["text"] for item in items if item.get("type") == "agent_message"]
        if len(messages) != 1 or any(item.get("type") not in {"reasoning", "agent_message"}
                                     for item in trace_items):
            raise RIError("review must use only the frozen packet and return a single structured answer")
        answer = from_json(messages[0])
        dimensions = ("correctness", "novelty", "significance", "reproducibility", "publication_readiness",
                      "alternatives", "disposition")
        if (not isinstance(answer, dict) or set(answer) != {*dimensions, "nonce"}
                or answer["nonce"] != pending["nonce"] or answer["disposition"] not in {"ACCEPT", "REVISE", "REJECT"}):
            raise RIError("review response does not bind the packet and required dimensions")
        with self.ledger.transaction() as db:
            if db.execute("""SELECT 1 FROM discovery_records WHERE kind='verified_review'
                AND (json_extract(payload,'$.packet')=? OR json_extract(payload,'$.session')=?)""",
                          (request, session)).fetchone():
                raise RIError("review packet or reviewer session is already consumed")
            artifact = self._private_asset(db, trace)
            payload = {"claim": pending["claim"], "packet": request, "session": session, "trace": artifact,
                       "qualification": "MODEL_TRACE_CHECKED", **{field: required(answer[field]) for field in dimensions}}
            return self._write_record(db, question, "verified_review", payload, (request, artifact))

    def counterexample(self, question: str, claim: str, assessment: str, scope: str) -> str:
        self._find(question, claim, "claim")
        result = self._find(question, assessment, "assessment")
        if result["verdict"] != "OPPOSES" or result["qualification"] != "PROTOCOL_VERIFIED":
            raise RIError("counterexample requires a qualified opposing assessment")
        return self._add(question, "counterexample", {"claim": claim, "assessment": assessment,
                                                      "scope": required(scope)}, (claim, assessment))

    def revise_claim(self, question: str, original: str, revised: str, counterexample: str, resolution: str) -> str:
        before = self._find(question, original, "claim")
        after = self._find(question, revised, "claim")
        case = self._find(question, counterexample, "counterexample")
        if (case["claim"] != original or before["scope"] == after["scope"]
                or before["author"] != after["author"] or case["assessment"] not in after["opposes"]):
            raise RIError("claim revision must change scope and account for its counterexample")
        order = [record["id"] for record in self.records(question) if record["kind"] == "claim"]
        if order.index(revised) <= order.index(original):
            raise RIError("claim revision must reference a newer claim")
        return self._add(question, "claim_revision", {"original": original, "revised": revised,
                    "counterexample": counterexample, "resolution": required(resolution)},
                         (original, revised, counterexample))

    def _hypothesis(self, question: str, hypothesis: str) -> None:
        with self.ledger.transaction(write=False) as db:
            if not db.execute("SELECT 1 FROM hypotheses WHERE id=? AND question=?", (hypothesis, question)).fetchone():
                raise RIError("plan must reference a hypothesis for the same question")

    def _find(self, question: str, identifier: str, kind: str) -> dict[str, Any]:
        for item in self.records(question):
            if item["id"] == identifier and item["kind"] == kind:
                return item
        raise RIError(f"unknown {kind} for this research question")

    def _add(self, question: str, kind: str, payload: dict[str, Any], sources: tuple[str, ...] = ()) -> str:
        with self.ledger.transaction() as db:
            return self._write_record(db, question, kind, payload, sources)

    def _write_record(self, db: sqlite3.Connection, question: str, kind: str,
                      payload: dict[str, Any], sources: tuple[str, ...]) -> str:
        for source in set(sources):
            if db.execute("SELECT 1 FROM artifacts WHERE id=?", (source,)).fetchone():
                continue
            legacy = db.execute("SELECT kind,payload FROM discovery_records WHERE id=? AND question=?",
                                (source, question)).fetchone()
            if legacy is None:
                raise RIError("discovery asset dependency is missing")
            envelope = ["discovery-v1", question, legacy["kind"], from_json(legacy["payload"])]
            if self._private_asset(db, canonical(envelope).encode()) != source:
                raise RIError("legacy discovery record integrity check failed")
        identifier = self._private_asset(db, canonical(["discovery-v1", question, kind, payload]).encode())
        db.execute("INSERT INTO discovery_records VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                   (identifier, question, kind, canonical(payload)))
        Campaigns._link_assets(db, identifier, *sources)
        return identifier

    def _private_asset(self, db: sqlite3.Connection, content: bytes) -> str:
        artifact = self.ledger._put(db, content)
        Campaigns._classify(db, artifact, list(Sensitivity).index(Sensitivity.PRIVATE))
        return artifact


def _scientific_verdict(rules: dict[str, Any], observation: dict[str, Any]) -> str:
    effects = observation["signed_effect"]
    if observation["disposition"] not in {"PROMOTED", "RECORDED", "EVALUATED_ONLY", "REPRODUCED"} or not effects:
        return "INVALID"
    if effects["min"] >= rules["support_at_least"]:
        return "SUPPORTS"
    if effects["max"] <= rules["oppose_at_most"]:
        return "OPPOSES"
    return "INCONCLUSIVE"
