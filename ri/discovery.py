"""Evidence-linked research decisions without a resident Agent or model dependency."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import secrets
import sqlite3
from typing import Any
from urllib.parse import urlsplit

from .contracts import (AGGREGATIONS, QUANTIFIER_FOR_AGGREGATION, RIError, VerificationAttestation,
                        canonical, digest, from_json, identity, integer, number)
from .campaign import Campaigns, DataPurpose, SearchRunChanged, Sensitivity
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
    unit: str | None = None
    direction: str | None = None
    aggregation: str = "min_paired_signed_effect"


@dataclass(frozen=True)
class EmpiricalProposition:
    hypothesis: str
    metric: str
    unit: str
    direction: str
    aggregation: str
    quantifier: str
    baseline: str
    candidate: str
    population: tuple[str, ...]
    threshold: float
    scope_bounds: tuple[str, ...]
    excluded_conditions: tuple[str, ...] = ()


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
            db.execute("CREATE INDEX IF NOT EXISTS discovery_records_question ON discovery_records(question)")
            dup_rev = db.execute("""SELECT 1 FROM discovery_records WHERE kind='claim_revision'
                GROUP BY json_extract(payload,'$.original') HAVING COUNT(*) > 1 LIMIT 1""").fetchone()
            if dup_rev is None:
                db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS discovery_claim_revision_once
                    ON discovery_records(json_extract(payload,'$.original')) WHERE kind='claim_revision'""")

    def records(self, question: str) -> list[dict[str, Any]]:
        with self.ledger.transaction(write=False) as db:
            return self._records_in_tx(db, question)

    @staticmethod
    def _records_in_tx(db: sqlite3.Connection, question: str) -> list[dict[str, Any]]:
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

    def source_snapshot(self, question: str, literature: str, content: bytes, *,
                        source_provenance: str = "OPERATOR_SUPPLIED",
                        content_kind: str = "OPERATOR_SUPPLIED_EXCERPT",
                        retrieval: dict[str, Any] | None = None) -> str:
        source = self._find(question, literature, "literature")
        if not content.strip():
            raise RIError("retrieved source content is empty")
        if source_provenance not in {"OPERATOR_SUPPLIED", "RETRIEVAL_RECEIPT_RECORDED"}:
            raise RIError("unknown source snapshot provenance")
        if content_kind not in {"OPERATOR_SUPPLIED_EXCERPT", "VERBATIM_EXCERPT",
                                "RESEARCHER_PARAPHRASE", "ANALYTIC_DERIVATION", "SYNTHETIC_FIXTURE"}:
            raise RIError("unknown source snapshot content_kind")
        if source_provenance == "RETRIEVAL_RECEIPT_RECORDED":
            if (not isinstance(retrieval, dict)
                    or not {"retrieved_at", "tool", "status"}.issubset(retrieval)):
                raise RIError("retrieval receipt requires retrieved_at, tool and status")
            if content_kind in {"SYNTHETIC_FIXTURE", "ANALYTIC_DERIVATION"}:
                raise RIError("synthetic fixture or local derivation cannot claim a retrieval receipt")
            authenticity = "UNVERIFIED_RETRIEVAL_METADATA"
        else:
            if retrieval is not None:
                raise RIError("operator-supplied snapshot cannot carry an unverified retrieval receipt")
            if content_kind == "SYNTHETIC_FIXTURE":
                authenticity = "SYNTHETIC_FIXTURE_NOT_PUBLISHED_SOURCE"
            elif content_kind == "ANALYTIC_DERIVATION":
                authenticity = "LOCAL_DERIVATION_NOT_PUBLISHED_SOURCE"
            else:
                authenticity = "OPERATOR_SUPPLIED_ONLY"
        with self.ledger.transaction() as db:
            artifact = self._private_asset(db, content)
            payload: dict[str, Any] = {
                "literature": literature, "source": source["source"], "artifact": artifact,
                "stage": "RETRIEVED", "source_provenance": source_provenance,
                "content_kind": content_kind,
                "url_authenticity": authenticity,
            }
            if retrieval is not None:
                payload["retrieval"] = retrieval
            return self._write_record(db, question, "source_snapshot", payload, (literature, artifact))

    def compare_source(self, question: str, snapshot: str, excerpt: str, locator: str, comparison: str) -> str:
        source = self._find(question, snapshot, "source_snapshot")
        excerpt = required(excerpt)
        with self.ledger.transaction(write=False) as db:
            content = self.ledger._read(db, source["artifact"])
        if excerpt.encode() not in content:
            raise RIError("source snapshot does not contain the cited excerpt")
        checked = self._add(question, "source_check", {
            "snapshot": snapshot, "stage": "SOURCE_CHECKED",
            "excerpt_sha256": digest(excerpt.encode()), "locator": required(locator),
            "source_provenance": source.get("source_provenance", "OPERATOR_SUPPLIED"),
            "content_kind": source.get("content_kind", "OPERATOR_SUPPLIED_EXCERPT"),
            "url_authenticity": source.get("url_authenticity", "OPERATOR_SUPPLIED_ONLY"),
        }, (snapshot,))
        return self._add(question, "source_comparison", {"source_check": checked, "stage": "COMPARED",
                                                          "comparison": required(comparison)}, (checked,))

    def plan(self, question: str, record: ResearchPlan, *, validation: ValidationContract | None = None) -> str:
        with self.ledger.transaction() as db:
            return self._plan_in_tx(db, question, record, validation=validation)

    def _plan_in_tx(self, db: sqlite3.Connection, question: str, record: ResearchPlan, *,
                    validation: ValidationContract | None = None) -> str:
        if not db.execute("SELECT 1 FROM hypotheses WHERE id=? AND question=?",
                          (record.hypothesis, question)).fetchone():
            raise RIError("plan must reference a hypothesis for the same question")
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
            if validation.aggregation not in AGGREGATIONS:
                raise RIError("unknown validation aggregation")
            if validation.direction is not None and validation.direction not in ("min", "max"):
                raise RIError("validation direction must be min or max")
            contract: dict[str, Any] = {
                "metric": required(validation.metric), "support_at_least": support,
                "oppose_at_most": oppose, "aggregation": validation.aggregation,
            }
            if validation.unit is not None:
                contract["unit"] = required(validation.unit)
            if validation.direction is not None:
                contract["direction"] = validation.direction
            payload["validation"] = contract
        return self._write_record(db, question, "plan", payload, ())

    def bind_trial(self, question: str, plan: str, trial: str) -> str:
        entry = self._find(question, plan, "plan")
        validation = entry.get("validation")
        if not validation:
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
            metric_contract = campaigns._metric_contract(db, inputs.campaign)
            if metric_contract is None:
                raise RIError("campaign has no frozen metric contract for scientific validation")
            if (validation["metric"] != metric_contract["name"]
                    or validation.get("unit") != metric_contract["unit"]
                    or validation.get("direction") != metric_contract["direction"]
                    or validation.get("aggregation", "min_paired_signed_effect") != metric_contract["aggregation"]):
                raise RIError("validation contract does not match the frozen campaign metric")
            split_id = campaigns._campaign_split_id(db, inputs.campaign)
            payload = {"plan": plan, "trial": trial, "hypothesis": entry["hypothesis"],
                       "campaign": inputs.campaign, "inputs": inputs.hashes, "purpose": purpose,
                       "seeds": list(inputs.protocol.seeds), "metric_contract": metric_contract,
                       "split_id": split_id, "validation": validation}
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
        return self._select_next_plan(self.plan_states(question), remaining_ms, bound=bound)

    @staticmethod
    def _select_next_plan(states: list[dict[str, Any]], remaining_ms: int, *,
                          bound: bool = False) -> dict[str, Any] | None:
        ready = [row for row in states if row["state"] == ("BOUND" if bound else "PENDING")
                 and row["cost_ms"] <= remaining_ms]
        return max(ready, default=None, key=lambda row: (
            row["expected_information"] * row["research_value"] / row["cost_ms"], row["id"]))

    def plan_states(self, question: str) -> list[dict[str, Any]]:
        with self.ledger.transaction(write=False) as db:
            return self._plan_states_in_tx(db, self._records_in_tx(db, question))

    def _plan_states_in_tx(self, db: sqlite3.Connection, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        completed = {row["plan"]: row for row in records if row["kind"] == "assessment"
                     and (row.get("qualification") in {"PROTOCOL_VERIFIED", "EXECUTION_INVALID"}
                          or not row.get("binding"))}
        bindings = {row["plan"]: row for row in records if row["kind"] == "trial_binding"}
        retired = {row["plan"] for row in records if row["kind"] == "plan_retirement"}
        states = []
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
        records = self.records(question)
        by_id = {record["id"]: record for record in records}
        entry = self._find_in_records(by_id, plan, "plan")
        if verdict not in {"SUPPORTS", "OPPOSES", "INCONCLUSIVE", "INVALID"} or not evidence:
            raise RIError("assessment requires a verdict and evidence references")
        observations = [self._find_in_records(by_id, ref, "observation") for ref in sorted(set(evidence))]
        qualification = "PROVISIONAL"
        binding = next((record for record in records
                        if record["kind"] == "trial_binding" and record["plan"] == plan), None)
        verified = [item for item in observations if item["qualification"] == "RECEIPT_VERIFIED"]
        if binding is not None:
            if len(verified) != 1 or verified[0]["trial"] != binding["trial"]:
                raise RIError("assessment requires the exact preregistered trial receipt")
            if (binding.get("metric_contract") is not None
                    and verified[0].get("metric_contract") != binding["metric_contract"]):
                raise RIError("observation metric contract does not match the frozen trial binding")
            if verified[0].get("inputs") is not None and verified[0]["inputs"] != binding["inputs"]:
                raise RIError("observation inputs do not match the frozen trial binding")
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

    def record_attestation(self, question: str, attestation: VerificationAttestation | dict[str, Any]) -> str:
        """Record an immutable, anti-conflation checked 3-axis (E, M, N) verification attestation (I7)."""
        parsed = VerificationAttestation.parse(attestation)
        return self._add(question, "verification_attestation", parsed.as_dict())

    def observe_run(self, question: str, trial: str, run: str, key: bytes, description: str) -> str:
        with self.ledger.transaction(write=False) as db:
            source = db.execute("""SELECT h.question FROM hypotheses h JOIN campaigns c ON c.hypothesis=h.id
                JOIN campaign_proposals p ON p.campaign=c.id WHERE p.id=?""", (trial,)).fetchone()
        if source is None or source["question"] != question:
            raise RIError("run must belong to the same research question")
        campaigns = Campaigns(self.ledger)
        inputs = campaigns.inputs(trial)
        evidence = campaigns.evidence(trial, run, key)
        feedback = campaigns.research_feedback(trial, run, key)
        return self._add(question, "observation", {
            "provenance": evidence["provenance"], "locator": evidence["receipt"],
            "trial": trial, "run": run, "qualification": "RECEIPT_VERIFIED",
            "inputs": inputs.hashes, "seeds": list(inputs.protocol.seeds),
            "sample_count": len(inputs.protocol.seeds),
            "metric_contract": evidence["metric_contract"],
            "split_id": evidence["split_id"],
            "timing_model": "SOFT_WALL_TIME_SAMPLE_BOUNDED",
            "signed_effect": feedback["signed_effect"],
            "disposition": evidence["disposition"],
            "description": required(description),
        }, (evidence["receipt"],))

    def proposition(self, question: str, spec: EmpiricalProposition,
                    supports: list[str], opposes: list[str]) -> str:
        """Mechanically verify a bounded structured empirical proposition against frozen evidence.

        Separates mechanically verified facts (verified_facts + canonical_proposition_digest)
        from unverified interpretive tags (scope_bounds, excluded_conditions). Any recorded
        opposition on the same hypothesis marks the proposition CONTESTED rather than
        PROTOCOL_SUPPORTED.
        """
        if not supports or set(supports) & set(opposes):
            raise RIError("proposition requires non-overlapping evidence references and positive support")
        self._hypothesis(question, spec.hypothesis)
        if spec.direction not in ("min", "max"):
            raise RIError("proposition direction must be min or max")
        if spec.aggregation not in AGGREGATIONS:
            raise RIError("unknown proposition aggregation")
        if spec.quantifier != QUANTIFIER_FOR_AGGREGATION[spec.aggregation]:
            raise RIError("proposition quantifier must match its frozen aggregation")
        threshold = number(spec.threshold)
        if threshold <= 0:
            raise RIError("proposition threshold must be positive")
        scope_bounds = tuple(sorted({required(item) for item in spec.scope_bounds}))
        if not scope_bounds:
            raise RIError("proposition requires explicit bounded scope")
        excluded = tuple(sorted({required(item) for item in spec.excluded_conditions}))
        declared_population = tuple(sorted({required(item) for item in spec.population}))
        if not declared_population:
            raise RIError("proposition requires explicit tested population identifiers")
        records = self.records(question)
        by_id = {row["id"]: row for row in records}
        support_records = []
        for identifier in sorted(set(supports)):
            rec = self._find_in_records(by_id, identifier, "assessment")
            if rec["verdict"] != "SUPPORTS" or rec["qualification"] != "PROTOCOL_VERIFIED":
                raise RIError("proposition supports must be PROTOCOL_VERIFIED supporting assessments")
            if rec["hypothesis"] != spec.hypothesis:
                raise RIError("proposition support does not match its hypothesis")
            support_records.append(rec)
        for identifier in sorted(set(opposes)):
            rec = self._find_in_records(by_id, identifier, "assessment")
            if rec["verdict"] != "OPPOSES" or rec["qualification"] != "PROTOCOL_VERIFIED":
                raise RIError("proposition oppositions must be PROTOCOL_VERIFIED opposing assessments")
            if rec["hypothesis"] != spec.hypothesis:
                raise RIError("proposition opposition does not match its hypothesis")
        expected_metric = {"name": required(spec.metric), "unit": required(spec.unit),
                           "direction": spec.direction, "aggregation": spec.aggregation}
        observed_population: set[str] = set()
        population_manifests: list[dict[str, Any]] = []
        min_support_threshold: float | None = None
        holdout_attestation = "NONE"
        reproduction = []
        with self.ledger.transaction(write=False) as db:
            for rec in support_records:
                binding_id = rec.get("binding")
                if not binding_id or binding_id not in by_id:
                    raise RIError("proposition requires bound trial evidence")
                binding = by_id[binding_id]
                if binding.get("metric_contract") != expected_metric:
                    raise RIError("proposition metric contract does not match the bound trial")
                if (binding["inputs"]["baseline"] != spec.baseline
                        or binding["inputs"]["candidate"] != spec.candidate):
                    raise RIError("proposition baseline or candidate does not match the bound trial")
                pop_key = str(binding.get("split_id") or binding["inputs"]["dataset"])
                observed_population.add(pop_key)
                population_manifests.append({
                    "population_id": pop_key,
                    "dataset": binding["inputs"]["dataset"],
                    "seeds": sorted(int(s) for s in binding.get("seeds", [])),
                    "split_id": binding.get("split_id"),
                    "purpose": binding.get("purpose"),
                })
                rule_threshold = float(binding["validation"]["support_at_least"])
                min_support_threshold = (rule_threshold if min_support_threshold is None
                                         else min(min_support_threshold, rule_threshold))
                if binding.get("purpose") == DataPurpose.FINAL_HOLDOUT and binding.get("split_id"):
                    split_row = db.execute("SELECT sealed FROM frozen_splits WHERE id=?",
                                           (binding["split_id"],)).fetchone()
                    exposure = Campaigns._split_exposure_mode(db, binding["split_id"])
                    if split_row is not None and int(split_row["sealed"]) == 1:
                        if exposure == "OPEN_REPLAY":
                            if holdout_attestation == "NONE":
                                holdout_attestation = "OPEN_REPLAY_CONSUMED"
                        else:
                            holdout_attestation = "OPERATOR_DECLARED_SEALED_CONSUMED"
                for obs_id in rec["evidence"]:
                    obs = by_id[obs_id]
                    if obs.get("qualification") == "RECEIPT_VERIFIED":
                        reproduction.append({field: obs[field] for field in ("trial", "run", "locator")})
        if tuple(sorted(observed_population)) != declared_population:
            raise RIError("proposition population does not match the evaluated splits or datasets")
        if min_support_threshold is None or threshold > min_support_threshold:
            raise RIError("proposition threshold exceeds the frozen supporting contract")
        population_manifests.sort(key=lambda item: (item["population_id"], item["seeds"]))
        direct_opps, related_opps, unresolved_app = self._classify_oppositions(
            records, spec.hypothesis, metric_contract=expected_metric,
            baseline=spec.baseline, candidate=spec.candidate,
        )
        unaddressed = sorted(set(direct_opps) - set(opposes))
        # Listing an opposition acknowledges it; it does not mechanically resolve a contradiction (F63/F74/F82).
        has_direct_opposition = bool(opposes) or bool(direct_opps)
        qualification = "CONTESTED" if has_direct_opposition else "PROTOCOL_SUPPORTED"
        verified_facts = {
            "hypothesis": spec.hypothesis, "metric": expected_metric["name"], "unit": expected_metric["unit"],
            "direction": spec.direction, "aggregation": spec.aggregation, "quantifier": spec.quantifier,
            "baseline": spec.baseline, "candidate": spec.candidate,
            "evaluated_population": population_manifests, "threshold": threshold,
            "supports": sorted(set(supports)),
        }
        canonical_digest = identity(["empirical-proposition-facts-v2", verified_facts])
        payload = {
            **verified_facts,
            "canonical_proposition_digest": canonical_digest,
            "population": list(declared_population),
            "scope_bounds": list(scope_bounds),
            "excluded_conditions": list(excluded),
            "interpretive_scope_tags": list(scope_bounds),
            "interpretive_exclusions": list(excluded),
            "scope_tags_verified": False,
            "opposes": sorted(set(opposes)),
            "acknowledged_oppositions": sorted(set(opposes)),
            "unaddressed_oppositions": unaddressed,
            "related_hypothesis_oppositions": related_opps,
            "unresolved_applicability_oppositions": unresolved_app,
            "holdout_attestation": holdout_attestation,
            "sealed_holdout_verified": holdout_attestation == "OPERATOR_DECLARED_SEALED_CONSUMED",
            "reproduction": reproduction,
            "qualification": qualification,
        }
        return self._add(question, "proposition", payload, (*supports, *opposes))

    def proposition_states(self, question: str) -> dict[str, dict[str, Any]]:
        """Dynamically evaluate current validity of every proposition against matching oppositions (F74/F82)."""
        with self.ledger.transaction(write=False) as db:
            return self._proposition_states_from_records(self._records_in_tx(db, question))

    @staticmethod
    def _index_verified_oppositions(records: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
        by_id: dict[str, dict[str, Any]] = {}
        opps_by_hyp: dict[str, list[dict[str, Any]]] = {}
        for rec in records:
            by_id[rec["id"]] = rec
            if (rec["kind"] == "assessment" and rec["verdict"] == "OPPOSES"
                    and rec["qualification"] == "PROTOCOL_VERIFIED"):
                opps_by_hyp.setdefault(rec["hypothesis"], []).append(rec)
        for opps in opps_by_hyp.values():
            opps.sort(key=lambda item: str(item["id"]))
        return by_id, opps_by_hyp

    @staticmethod
    def _proposition_states_from_records(
        records: list[dict[str, Any]], *,
        by_id: dict[str, dict[str, Any]] | None = None,
        opps_by_hyp: dict[str, list[dict[str, Any]]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        if by_id is None or opps_by_hyp is None:
            by_id, opps_by_hyp = Discovery._index_verified_oppositions(records)
        states: dict[str, dict[str, Any]] = {}
        for prop in (r for r in records if r["kind"] == "proposition"):
            pid = prop["id"]
            hyp = prop["hypothesis"]
            prop_mc = {
                "name": prop.get("metric"), "unit": prop.get("unit"),
                "direction": prop.get("direction"), "aggregation": prop.get("aggregation"),
            }
            direct_opps, related_opps, unresolved_app = Discovery._classify_oppositions(
                records, hyp, metric_contract=prop_mc,
                baseline=prop.get("baseline"), candidate=prop.get("candidate"),
                by_id=by_id, opp_records=opps_by_hyp.get(hyp, []),
            )
            ack = set(prop.get("opposes", []))
            new_opps = sorted(set(direct_opps) - ack)
            if direct_opps or ack:
                current_status = "CONTESTED"
            else:
                current_status = str(prop["qualification"])
            states[pid] = {
                "id": pid,
                "creation_qualification": prop["qualification"],
                "initial_qualification": prop["qualification"],
                "current_evidence_status": current_status,
                "current_status": current_status,
                "direct_oppositions": direct_opps,
                "unresolved_applicability_oppositions": unresolved_app,
                "related_hypothesis_oppositions": related_opps,
                "acknowledged_oppositions": sorted(ack),
                "new_oppositions_since_creation": new_opps,
                "stale_due_to_new_oppositions": bool(new_opps),
                "holdout_attestation": prop.get("holdout_attestation", "NONE"),
                "scope_tags_verified": bool(prop.get("scope_tags_verified", False)),
            }
        return states

    def claim(self, question: str, author: str, statement: str, scope: str,
              supports: list[str], opposes: list[str], *, assumptions: tuple[str, ...] = (),
              open_questions: tuple[str, ...] = (), author_session: str | None = None,
              proposition: str | None = None, excluded_conditions: tuple[str, ...] = ()) -> str:
        if not supports or set(supports) & set(opposes):
            raise RIError("claim requires non-overlapping evidence references and positive support")
        records = self.records(question)
        by_id = {r["id"]: r for r in records}
        assessments = []
        for identifier, verdict in [(item, "SUPPORTS") for item in supports] + [(item, "OPPOSES") for item in opposes]:
            record = by_id.get(identifier)
            if record is None or record["kind"] != "assessment":
                raise RIError("unknown assessment for this research question")
            if record["verdict"] != verdict:
                raise RIError("claim reference contradicts its evidence role")
            assessments.append(record)
        hypotheses = {item["hypothesis"] for item in assessments}
        qualified_assessments = (len(hypotheses) == 1
                                 and all(item["qualification"] == "PROTOCOL_VERIFIED" for item in assessments))
        prop_record: dict[str, Any] | None = None
        if proposition is not None:
            prop_record = by_id.get(proposition)
            if prop_record is None or prop_record["kind"] != "proposition":
                raise RIError("unknown proposition for this research question")
            if (len(hypotheses) != 1 or prop_record["hypothesis"] != next(iter(hypotheses))
                    or set(prop_record["supports"]) != set(supports)
                    or not set(prop_record["opposes"]).issubset(set(opposes))):
                raise RIError("claim evidence does not match the linked empirical proposition")
        unaddressed: list[str] = []
        if len(hypotheses) == 1:
            hyp = next(iter(hypotheses))
            mc, base, cand = self._target_scope_for_claim(records, prop_record, assessments)
            direct_opps, _, _ = self._classify_oppositions(records, hyp, metric_contract=mc,
                                                           baseline=base, candidate=cand)
            unaddressed = sorted(set(direct_opps) - set(opposes))
        prop_qualification = "UNBOUND"
        dependencies: list[str] = [*supports, *opposes]
        if prop_record is not None:
            prop_qualification = "CONTESTED" if (unaddressed or opposes) else str(prop_record["qualification"])
            dependencies.append(str(proposition))
            qualification = ("BOUND_INTERPRETATION"
                             if prop_qualification == "PROTOCOL_SUPPORTED" and not unaddressed
                             else "CONTESTED_INTERPRETATION")
        elif qualified_assessments:
            qualification = "CONTESTED_INTERPRETATION" if (unaddressed or opposes) else "PROSE_UNBOUND"
        else:
            qualification = "PROVISIONAL"
        reproduction = []
        observations = {record["id"]: record for record in records if record["kind"] == "observation"}
        for identifier in sorted({ref for result in assessments for ref in result["evidence"]}):
            evidence = observations[identifier]
            if evidence["qualification"] == "RECEIPT_VERIFIED":
                reproduction.append({field: evidence[field] for field in ("trial", "run", "locator")})
        return self._add(question, "claim", {
            "author": required(author), "statement": required(statement),
            "scope": required(scope), "supports": sorted(set(supports)), "opposes": sorted(set(opposes)),
            "unaddressed_oppositions": unaddressed,
            "excluded_conditions": sorted({required(item) for item in excluded_conditions}),
            "assumptions": [required(item) for item in assumptions],
            "open_questions": [required(item) for item in open_questions], "author_session": author_session,
            "proposition": proposition, "proposition_qualification": prop_qualification,
            "narrative_qualification": "UNREVIEWED_PROSE",
            "reproduction": reproduction, "qualification": qualification,
        }, tuple(dependencies))

    def review(self, question: str, claim: str, record: IndependentReview) -> str:
        source = self._find(question, claim, "claim")
        values = {field: required(value) for field, value in asdict(record).items()}
        if source["author"] == values["reviewer"] or values["disposition"] not in {"ACCEPT", "REVISE", "REJECT"}:
            raise RIError("review needs a separate reviewer identity and valid disposition")
        return self._add(question, "review", {
            "claim": claim, "qualification": "SELF_REPORTED",
            "peer_review_equivalent": False, **values,
        }, (claim,))

    def review_packet(self, question: str, claim: str, material: dict[str, Any], *,
                      require_complete: bool = True,
                      material_artifacts: tuple[str, ...] = ()) -> tuple[str, dict[str, Any]]:
        if not isinstance(material, dict):
            raise RIError("review material must be a JSON object")
        source = self._find(question, claim, "claim")
        records = self.records(question)
        by_id = {r["id"]: r for r in records}
        state = self._claim_states_from_records(records)[claim]
        counterexamples = [r for r in records if r["kind"] == "counterexample"
                           and r["id"] in state["unresolved_counterexamples"]]
        # Structured inclusion check (F66): reject opaque substring tricks in free-text notes!
        declared_ce_ids: set[str] = set()
        raw_ces = material.get("counterexamples")
        if isinstance(raw_ces, list):
            for entry in raw_ces:
                if isinstance(entry, str):
                    declared_ce_ids.add(entry)
                elif isinstance(entry, dict) and isinstance(entry.get("id"), str):
                    declared_ce_ids.add(entry["id"])
        declared_opp_ids: set[str] = set()
        raw_opps = material.get("oppositions")
        if isinstance(raw_opps, list):
            for entry in raw_opps:
                if isinstance(entry, str):
                    declared_opp_ids.add(entry)
                elif isinstance(entry, dict) and isinstance(entry.get("id"), str):
                    declared_opp_ids.add(entry["id"])
        covered_opps = {ce["assessment"] for ce in counterexamples if ce["id"] in declared_ce_ids}
        missing_ce = [ce["id"] for ce in counterexamples if ce["id"] not in declared_ce_ids]
        missing_opp = [opp for opp in state["unaddressed_oppositions"]
                       if opp not in declared_opp_ids and opp not in covered_opps]
        missing = sorted(set(missing_ce + missing_opp))
        if require_complete and missing:
            raise RIError("review packet omits recorded counterexamples or unaddressed oppositions")
        material_complete = not missing
        # Auto-assemble reviewer-readable evidence dossier so a tool-less reviewer sees real numbers & conditions
        evidence_dossier = {
            "claim_status": state["status"],
            "proposition": by_id.get(source["proposition"]) if source.get("proposition") else None,
            "supporting_assessments": [
                {
                    "id": aid, "verdict": by_id[aid]["verdict"], "analysis": by_id[aid]["analysis"],
                    "qualification": by_id[aid]["qualification"],
                    "observations": [
                        {k: by_id[oid].get(k) for k in ("id", "signed_effect", "metric_contract",
                                                        "disposition", "sample_count", "provenance")}
                        for oid in by_id[aid]["evidence"] if oid in by_id
                    ],
                }
                for aid in source["supports"] if aid in by_id
            ],
            "opposing_assessments": [
                {
                    "id": aid, "verdict": by_id[aid]["verdict"], "analysis": by_id[aid]["analysis"],
                    "qualification": by_id[aid]["qualification"],
                    "observations": [
                        {k: by_id[oid].get(k) for k in ("id", "signed_effect", "metric_contract",
                                                        "disposition", "sample_count", "provenance")}
                        for oid in by_id[aid]["evidence"] if oid in by_id
                    ],
                }
                for aid in sorted(set(source["opposes"]) | set(state["unaddressed_oppositions"])) if aid in by_id
            ],
            "recorded_counterexamples": [
                {"id": ce["id"], "scope": ce["scope"], "condition": ce.get("condition"),
                 "assessment": ce["assessment"],
                 "assessment_analysis": by_id.get(ce["assessment"], {}).get("analysis")}
                for ce in counterexamples
            ],
            "unresolved_counterexamples": state["unresolved_counterexamples"],
            "unaddressed_oppositions": state["unaddressed_oppositions"],
        }
        packet = {
            "nonce": secrets.token_hex(24), "statement": source["statement"], "scope": source["scope"],
            "assumptions": source.get("assumptions", []), "evidence_dossier": evidence_dossier,
            "material": material, "material_complete": material_complete,
        }
        snapshot_count = len(records)
        snapshot_latest = records[-1]["id"] if records else None
        with self.ledger.transaction() as db:
            packet_artifact = self._private_asset(db, canonical(packet).encode())
            deps = (claim, packet_artifact, *source["supports"], *source["opposes"],
                    *state["unresolved_counterexamples"], *material_artifacts)
            request = self._write_record(db, question, "review_packet", {
                "claim": claim, "packet_sha256": identity(packet), "packet_artifact": packet_artifact,
                "nonce": packet["nonce"], "material_complete": material_complete,
                "missing_counterexamples": missing,
                "snapshot_record_count": snapshot_count, "snapshot_latest_record_id": snapshot_latest,
            }, deps)
        return request, packet

    def record_review_trace(self, question: str, request: str, packet: dict[str, Any], trace: bytes, *,
                            trace_origin: str = "SUPPLIED_TRACE_FILE",
                            model: str | None = None,
                            trust_boundary: str = "UNVERIFIED_EXTERNAL_TRACE") -> str:
        if trace_origin not in {"OPERATOR_CAPTURED_CLI", "SUPPLIED_TRACE_FILE"}:
            raise RIError("unknown review trace origin")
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
        author_session = source.get("author_session")
        author_session_known = isinstance(author_session, str) and bool(author_session.strip())
        if author_session_known and session == author_session:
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
        material_complete = bool(pending.get("material_complete", True))
        qualification = ("OPERATOR_TRACE_CHECKED"
                         if trace_origin == "OPERATOR_CAPTURED_CLI" and author_session_known and material_complete
                         else "TRACE_STRUCTURE_ONLY")
        origin_attestation = ("OPERATOR_DECLARATION_NOT_CRYPTOGRAPHIC_PROOF"
                              if trace_origin == "OPERATOR_CAPTURED_CLI"
                              else "EXTERNAL_UNVERIFIED_IMPORT")
        with self.ledger.transaction() as db:
            if db.execute("""SELECT 1 FROM discovery_records WHERE kind='verified_review'
                AND (json_extract(payload,'$.packet')=? OR json_extract(payload,'$.session')=?)""",
                          (request, session)).fetchone():
                raise RIError("review packet or reviewer session is already consumed")
            artifact = self._private_asset(db, trace)
            payload = {
                "claim": pending["claim"], "packet": request,
                "packet_artifact": pending.get("packet_artifact"),
                "input_sha256": pending["packet_sha256"],
                "snapshot_record_count": pending.get("snapshot_record_count"),
                "session": session, "trace": artifact,
                "trace_origin": trace_origin,
                "origin_attestation": origin_attestation,
                "model": None if model is None else required(model),
                "trust_boundary": required(trust_boundary),
                "author_session_known": author_session_known,
                "material_complete": material_complete,
                "peer_review_equivalent": False,
                "qualification": qualification,
                **{field: required(answer[field]) for field in dimensions},
            }
            deps = (request, artifact, *(
                (pending["packet_artifact"],) if pending.get("packet_artifact") else ()))
            return self._write_record(db, question, "verified_review", payload, deps)

    def review_freshness(self, question: str, review_id: str) -> dict[str, Any]:
        """Check whether new counterexamples or oppositions arrived after a review packet snapshot."""
        records = self.records(question)
        review = next((r for r in records if r["id"] == review_id and r["kind"] == "verified_review"), None)
        if review is None:
            raise RIError("unknown verified_review for this research question")
        snap_count = review.get("snapshot_record_count")
        later = records[snap_count:] if isinstance(snap_count, int) else []
        new_evidence = [r["id"] for r in later if r["kind"] in {"counterexample", "claim_revision"}
                        or (r["kind"] == "assessment" and r.get("verdict") == "OPPOSES")]
        return {
            "review": review_id, "claim": review["claim"],
            "snapshot_record_count": snap_count,
            "freshness": "STALE_NEW_EVIDENCE" if new_evidence else "CURRENT",
            "new_evidence_since_snapshot": new_evidence,
        }

    def counterexample(self, question: str, claim: str, assessment: str, scope: str, *,
                       condition: str | None = None) -> str:
        target = self._find(question, claim, "claim")
        result = self._find(question, assessment, "assessment")
        if result["verdict"] != "OPPOSES" or result["qualification"] != "PROTOCOL_VERIFIED":
            raise RIError("counterexample requires a qualified opposing assessment")
        payload: dict[str, Any] = {
            "claim": claim, "assessment": assessment,
            "scope": required(scope),
            "condition": required(condition if condition is not None else scope),
        }
        if target.get("proposition"):
            payload["proposition"] = target["proposition"]
        return self._add(question, "counterexample", payload, (claim, assessment))

    def revise_claim(self, question: str, original: str, revised: str, counterexample: str, resolution: str, *,
                     resolved_counterexamples: tuple[str, ...] | None = None) -> str:
        """Atomically verify head state, counterexamples, and write single-successor revision (F73)."""
        resolved_ids = tuple(sorted(set(resolved_counterexamples or (counterexample,))))
        if counterexample not in resolved_ids:
            resolved_ids = tuple(sorted({*resolved_ids, counterexample}))
        cleaned_resolution = required(resolution)
        with self.ledger.transaction() as db:
            records = self._records_in_tx(db, question)
            by_id = {r["id"]: r for r in records}
            before = by_id.get(original)
            if before is None or before["kind"] != "claim":
                raise RIError("unknown claim for this research question")
            after = by_id.get(revised)
            if after is None or after["kind"] != "claim":
                raise RIError("unknown claim for this research question")
            cases = []
            for cid in resolved_ids:
                case = by_id.get(cid)
                if case is None or case["kind"] != "counterexample":
                    raise RIError("unknown counterexample for this research question")
                cases.append(case)
            states = self._claim_states_from_records(records)
            if (before["scope"].strip().lower() == after["scope"].strip().lower()
                    or before["author"] != after["author"]):
                raise RIError("claim revision must meaningfully change scope under the same author")
            open_on_original = set(states[original]["unresolved_counterexamples"])
            for case in cases:
                if (case["claim"] != original and case["id"] not in open_on_original) or (
                    case["assessment"] not in after["opposes"]
                ):
                    raise RIError("claim revision must change scope and account for its counterexample")
            if before.get("proposition"):
                if not after.get("proposition"):
                    raise RIError("revising a proposition-bound claim requires a revised empirical proposition")
                before_prop = by_id.get(before["proposition"])
                after_prop = by_id.get(after["proposition"])
                if (before_prop is None or before_prop["kind"] != "proposition"
                        or after_prop is None or after_prop["kind"] != "proposition"):
                    raise RIError("unknown proposition for this research question")
                narrowed = (
                    set(after_prop.get("excluded_conditions", [])) > set(before_prop.get("excluded_conditions", []))
                    or set(after_prop["scope_bounds"]) < set(before_prop["scope_bounds"])
                )
                if not narrowed:
                    raise RIError("revised proposition must narrow scope bounds or add excluded conditions")
            order = [record["id"] for record in records if record["kind"] == "claim"]
            if order.index(revised) <= order.index(original):
                raise RIError("claim revision must reference a newer claim")
            remaining = sorted(open_on_original - set(resolved_ids))
            payload = {
                "original": original, "revised": revised,
                "counterexample": counterexample,
                "resolved_counterexamples": list(resolved_ids),
                "remaining_counterexamples": remaining,
                "exclusion_verification": "INTERPRETIVE_UNVERIFIED_REQUIRES_REVIEW",
                "resolution": cleaned_resolution,
            }
            identifier = identity(["discovery-v1", question, "claim_revision", payload])
            if identifier in by_id:
                return identifier
            if states[original]["status"] == "SUPERSEDED":
                raise RIError("original claim is already superseded; revise the current head claim instead")
            try:
                return self._write_record(db, question, "claim_revision", payload, (original, revised, *resolved_ids))
            except sqlite3.IntegrityError as error:
                raise RIError("original claim is already superseded; concurrent revision rejected") from error

    def claim_states(self, question: str) -> dict[str, dict[str, Any]]:
        """Derive authoritative 3-axis state (creation, lifecycle, current evidence) for every claim."""
        with self.ledger.transaction(write=False) as db:
            return self._claim_states_from_records(self._records_in_tx(db, question))

    @staticmethod
    def _claim_states_from_records(
        records: list[dict[str, Any]], *,
        prop_states: dict[str, dict[str, Any]] | None = None,
        by_id: dict[str, dict[str, Any]] | None = None,
        opps_by_hyp: dict[str, list[dict[str, Any]]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        if by_id is None or opps_by_hyp is None:
            by_id, opps_by_hyp = Discovery._index_verified_oppositions(records)
        claims = [r for r in records if r["kind"] == "claim"]
        revisions = [r for r in records if r["kind"] == "claim_revision"]
        counterexamples = [r for r in records if r["kind"] == "counterexample"]
        if prop_states is None:
            prop_states = Discovery._proposition_states_from_records(
                records, by_id=by_id, opps_by_hyp=opps_by_hyp,
            )
        superseded_by: dict[str, list[str]] = {c["id"]: [] for c in claims}
        inherited_unresolved: dict[str, set[str]] = {c["id"]: set() for c in claims}
        direct_ce: dict[str, set[str]] = {c["id"]: set() for c in claims}
        for ce in counterexamples:
            if ce["claim"] in direct_ce:
                direct_ce[ce["claim"]].add(ce["id"])
        resolved_by_rev: dict[str, set[str]] = {c["id"]: set() for c in claims}
        for rev in revisions:
            orig, new = rev["original"], rev["revised"]
            if orig in superseded_by and new not in superseded_by[orig]:
                superseded_by[orig].append(new)
            resolved = set(rev.get("resolved_counterexamples") or [rev["counterexample"]])
            resolved_by_rev[orig].update(resolved)
            still_open = (direct_ce.get(orig, set()) | inherited_unresolved.get(orig, set())) - resolved
            if new in inherited_unresolved:
                inherited_unresolved[new].update(still_open)
        states: dict[str, dict[str, Any]] = {}
        for claim in claims:
            cid = claim["id"]
            assessments = [by_id[aid] for aid in (*claim["supports"], *claim["opposes"])
                           if aid in by_id and by_id[aid]["kind"] == "assessment"]
            hypotheses = {r["hypothesis"] for r in assessments}
            prop_id = claim.get("proposition")
            prop_rec = by_id.get(prop_id) if isinstance(prop_id, str) else None
            direct_opps: list[str] = []
            related_opps: list[dict[str, Any]] = []
            if len(hypotheses) == 1:
                hyp = next(iter(hypotheses))
                mc, base, cand = Discovery._target_scope_for_claim(records, prop_rec, assessments)
                direct_opps, related_opps, _ = Discovery._classify_oppositions(
                    records, hyp, metric_contract=mc, baseline=base, candidate=cand,
                    by_id=by_id, opp_records=opps_by_hyp.get(hyp, []),
                )
            unaddressed = sorted(set(direct_opps) - set(claim["opposes"]))
            unresolved = sorted((direct_ce[cid] | inherited_unresolved[cid]) - resolved_by_rev[cid])
            supers = superseded_by[cid]
            if supers:
                lifecycle = "SUPERSEDED"
            elif unresolved or unaddressed:
                lifecycle = "CONTESTED"
            else:
                lifecycle = "ACTIVE"
            has_bound_prop = isinstance(prop_id, str) and prop_id in prop_states
            if has_bound_prop:
                evidence_status = prop_states[str(prop_id)]["current_evidence_status"]
                if unresolved or unaddressed:
                    evidence_status = "CONTESTED"
            elif unresolved or unaddressed or direct_opps or claim["opposes"]:
                evidence_status = "CONTESTED"
            elif (len(hypotheses) == 1
                  and all(r["qualification"] == "PROTOCOL_VERIFIED" for r in assessments)):
                # Unbound prose claims NEVER escalate to PROTOCOL_SUPPORTED dynamically (F48/F82).
                evidence_status = "UNBOUND_PROSE_OBSERVED"
            else:
                evidence_status = "PROVISIONAL"
            proposition_evidence_uncontested = (
                has_bound_prop
                and lifecycle == "ACTIVE"
                and evidence_status == "PROTOCOL_SUPPORTED"
                and not unresolved and not unaddressed and not claim["opposes"]
            )
            states[cid] = {
                "id": cid, "status": lifecycle, "lifecycle": lifecycle,
                "creation_qualification": claim["qualification"],
                "current_evidence_status": evidence_status,
                "proposition_evidence_uncontested": proposition_evidence_uncontested,
                "narrative_reviewed": False,
                "qualification_scope": "PROPOSITION_EVIDENCE_ONLY_PROSE_UNREVIEWED",
                # Free-text claim prose is never mechanically reviewed as scientifically uncontested (F86).
                "scientifically_uncontested": False,
                "superseded_by": supers[-1] if supers else None,
                "superseded_by_all": supers,
                "has_historical_fork": len(supers) > 1,
                "unresolved_counterexamples": unresolved,
                "unaddressed_oppositions": unaddressed,
                "related_hypothesis_oppositions": related_opps,
                "qualification": claim["qualification"],
                "proposition": prop_id,
                "proposition_qualification": claim.get("proposition_qualification"),
                "narrative_qualification": claim.get("narrative_qualification", "UNREVIEWED_PROSE"),
            }
        return states

    def _public_projection_in_tx(self, db: sqlite3.Connection, question: str, *,
                                 public_only: bool) -> dict[str, Any]:
        """Single read-snapshot public projection (F60): zero leakage of private/holdout plans or canaries."""
        if not Campaigns._is_question_public(db, question):
            raise RIError("question is not approved for public export")
        all_records = self._records_in_tx(db, question)
        by_id, opps_by_hyp = self._index_verified_oppositions(all_records)
        full_prop_states = self._proposition_states_from_records(
            all_records, by_id=by_id, opps_by_hyp=opps_by_hyp,
        )
        full_claim_states = self._claim_states_from_records(
            all_records, prop_states=full_prop_states, by_id=by_id, opps_by_hyp=opps_by_hyp,
        )
        # Identify plans tied to holdout or non-PUBLIC campaigns
        bindings_by_plan = {r["plan"]: r for r in all_records if r["kind"] == "trial_binding"}
        excluded_ids: set[str] = set()
        for rec in all_records:
            rid, kind = rec["id"], rec["kind"]
            if kind in {"source_snapshot", "review_packet", "verified_review"}:
                excluded_ids.add(rid)
                continue
            rank = Campaigns._artifact_rank(db, rid)
            if rank is not None and rank > 0:
                excluded_ids.add(rid)
                continue
            if kind == "plan":
                if rec.get("fidelity") == "holdout":
                    excluded_ids.add(rid)
                    continue
                b = bindings_by_plan.get(rid)
                if b is not None:
                    c_row = db.execute("SELECT * FROM campaigns WHERE id=?", (b["campaign"],)).fetchone()
                    if (c_row is None
                            or Campaigns._data_purpose(db, b["campaign"]) == DataPurpose.FINAL_HOLDOUT
                            or Campaigns._sensitivity(db, c_row) > 0):
                        excluded_ids.add(rid)
                        continue
            if kind == "trial_binding":
                c_row = db.execute("SELECT * FROM campaigns WHERE id=?", (rec["campaign"],)).fetchone()
                if (c_row is None
                        or Campaigns._data_purpose(db, rec["campaign"]) == DataPurpose.FINAL_HOLDOUT
                        or Campaigns._sensitivity(db, c_row) > 0):
                    excluded_ids.add(rid)
                    continue
        # Transitive closure (O(N+E) reverse-edge BFS least fixed point): exclude any record referencing excluded IDs.
        dependents: dict[str, list[str]] = {}
        for rec in all_records:
            rid = rec["id"]
            refs: list[str] = []
            for field in ("plan", "binding", "snapshot", "source_check", "claim", "assessment",
                          "original", "revised", "counterexample", "proposition"):
                val = rec.get(field)
                if isinstance(val, str):
                    refs.append(val)
            for field in ("evidence", "supports", "opposes", "unaddressed_oppositions",
                          "acknowledged_oppositions", "resolved_counterexamples",
                          "remaining_counterexamples", "unresolved_applicability_oppositions"):
                vals = rec.get(field)
                if isinstance(vals, list):
                    refs.extend(v for v in vals if isinstance(v, str))
            rel_opps = rec.get("related_hypothesis_oppositions")
            if isinstance(rel_opps, list):
                refs.extend(item["id"] for item in rel_opps
                            if isinstance(item, dict) and isinstance(item.get("id"), str))
            for ref in refs:
                dependents.setdefault(ref, []).append(rid)
        queue = list(excluded_ids)
        while queue:
            curr = queue.pop()
            for dep in dependents.get(curr, ()):
                if dep not in excluded_ids:
                    excluded_ids.add(dep)
                    queue.append(dep)
        if excluded_ids and not public_only:
            raise RIError("public export blocked by non-public or holdout dependencies")
        visible = [r for r in all_records if r["id"] not in excluded_ids]
        visible_ids = {r["id"] for r in visible}
        plans = self._plan_states_in_tx(db, visible)
        # Project claim states without leaking excluded IDs while preserving honest CONTESTED flag!
        active, contested, superseded = [], [], []
        for claim in (r for r in visible if r["kind"] == "claim"):
            cid = claim["id"]
            full_st = full_claim_states[cid]
            pub_unresolved = [x for x in full_st["unresolved_counterexamples"] if x in visible_ids]
            pub_unaddr = [x for x in full_st["unaddressed_oppositions"] if x in visible_ids]
            has_redacted = (len(pub_unresolved) < len(full_st["unresolved_counterexamples"])
                            or len(pub_unaddr) < len(full_st["unaddressed_oppositions"]))
            sup_by = full_st["superseded_by"] if full_st["superseded_by"] in visible_ids else None
            redacted_superseded = full_st["status"] == "SUPERSEDED" and sup_by is None
            proj_st = {
                "id": cid, "status": full_st["status"], "lifecycle": full_st["lifecycle"],
                "creation_qualification": full_st["creation_qualification"],
                "current_evidence_status": full_st["current_evidence_status"],
                "proposition_evidence_uncontested": full_st["proposition_evidence_uncontested"],
                "narrative_reviewed": False,
                "qualification_scope": full_st["qualification_scope"],
                "scientifically_uncontested": False,
                "superseded_by": sup_by,
                "redacted_superseding_claim": redacted_superseded,
                "has_historical_fork": full_st["has_historical_fork"],
                "unresolved_counterexamples": pub_unresolved,
                "unaddressed_oppositions": pub_unaddr,
                "related_hypothesis_oppositions": [
                    item for item in full_st["related_hypothesis_oppositions"] if item["id"] in visible_ids
                ],
                "has_redacted_contestation": has_redacted,
                "qualification": claim["qualification"],
                "proposition": claim.get("proposition") if claim.get("proposition") in visible_ids else None,
                "proposition_qualification": claim.get("proposition_qualification"),
                "narrative_qualification": claim.get("narrative_qualification", "UNREVIEWED_PROSE"),
            }
            item = {**claim, "lifecycle": proj_st}
            if proj_st["status"] == "ACTIVE":
                active.append(item)
            elif proj_st["status"] == "CONTESTED":
                contested.append(item)
            else:
                superseded.append(item)
        propositions = []
        for prop in (r for r in visible if r["kind"] == "proposition"):
            pst = full_prop_states[prop["id"]]
            pub_new = [x for x in pst["new_oppositions_since_creation"] if x in visible_ids]
            pub_related = [item for item in pst["related_hypothesis_oppositions"] if item["id"] in visible_ids]
            propositions.append({
                **prop,
                "current_state": {
                    "creation_qualification": pst["creation_qualification"],
                    "current_evidence_status": pst["current_evidence_status"],
                    "current_status": pst["current_status"],
                    "initial_qualification": pst["initial_qualification"],
                    "stale_due_to_new_oppositions": pst["stale_due_to_new_oppositions"],
                    "new_oppositions_since_creation": pub_new,
                    "related_hypothesis_oppositions": pub_related,
                    "has_redacted_opposition": len(pub_new) < len(pst["new_oppositions_since_creation"]),
                    "holdout_attestation": pst["holdout_attestation"],
                    "scope_tags_verified": pst["scope_tags_verified"],
                },
            })
        return {
            "question": question, "audience": "public",
            "redacted_private_records": len(excluded_ids),
            "records": visible,
            "propositions": propositions,
            "active_claims": active, "contested_claims": contested, "superseded_claims": superseded,
            "counterexamples": [r for r in visible if r["kind"] == "counterexample"],
            "formal_identities": [r for r in visible if r["kind"] == "formal_identity"],
            "attestations": [r for r in visible if r["kind"] == "verification_attestation"],
            "literature": [r for r in visible if r["kind"] == "literature"],
            "plans": plans,
        }

    def export_bundle(self, question: str, *, audience: str = "operator",
                      public_only: bool = False) -> dict[str, Any]:
        """Export an audience-checked research summary from one consistent read transaction."""
        if audience not in {"operator", "public"}:
            raise RIError("audience must be operator or public")
        with self.ledger.transaction(write=False) as db:
            if audience == "public":
                proj = self._public_projection_in_tx(db, question, public_only=public_only)
                proj.pop("records", None)
                return proj
            records = self._records_in_tx(db, question)
            by_id, opps_by_hyp = self._index_verified_oppositions(records)
            prop_states = self._proposition_states_from_records(records, by_id=by_id, opps_by_hyp=opps_by_hyp)
            states = self._claim_states_from_records(
                records, prop_states=prop_states, by_id=by_id, opps_by_hyp=opps_by_hyp,
            )
            claims_by_id = {r["id"]: r for r in records if r["kind"] == "claim"}
            active, contested, superseded = [], [], []
            for cid, st in states.items():
                item = {**claims_by_id[cid], "lifecycle": st}
                if st["status"] == "ACTIVE":
                    active.append(item)
                elif st["status"] == "CONTESTED":
                    contested.append(item)
                else:
                    superseded.append(item)
            propositions = [{**r, "current_state": prop_states[r["id"]]}
                            for r in records if r["kind"] == "proposition"]
            return {
                "question": question, "audience": "operator",
                "redacted_private_records": 0,
                "propositions": propositions,
                "active_claims": active, "contested_claims": contested, "superseded_claims": superseded,
                "counterexamples": [r for r in records if r["kind"] == "counterexample"],
                "formal_identities": [r for r in records if r["kind"] == "formal_identity"],
                "attestations": [r for r in records if r["kind"] == "verification_attestation"],
                "literature": [r for r in records if r["kind"] == "literature"],
                "plans": self._plan_states_in_tx(db, records),
            }

    @staticmethod
    def _target_scope_for_claim(records: list[dict[str, Any]], prop_record: dict[str, Any] | None,
                                assessments: list[dict[str, Any]]
                                ) -> tuple[dict[str, Any] | None, str | None, str | None]:
        del records, assessments
        if prop_record is not None:
            mc = {
                "name": prop_record.get("metric"), "unit": prop_record.get("unit"),
                "direction": prop_record.get("direction"), "aggregation": prop_record.get("aggregation"),
            }
            return (mc, prop_record.get("baseline"), prop_record.get("candidate"))
        # Unbound prose claims lack a frozen (metric_contract, baseline, candidate) scope; stay conservative (F74/F82).
        return (None, None, None)

    @staticmethod
    def _classify_oppositions(records: list[dict[str, Any]], hypothesis: str, *,
                              metric_contract: dict[str, Any] | None = None,
                              baseline: str | None = None,
                              candidate: str | None = None,
                              by_id: dict[str, dict[str, Any]] | None = None,
                              opp_records: list[dict[str, Any]] | None = None
                              ) -> tuple[list[str], list[dict[str, Any]], list[str]]:
        """3-state opposition matching (direct / related / unresolved_applicability) under F74/F82."""
        if by_id is None:
            by_id = {r["id"]: r for r in records}
        direct: list[str] = []
        related: list[dict[str, Any]] = []
        unresolved_app: list[str] = []
        source_records = opp_records if opp_records is not None else records
        for rec in source_records:
            if (rec["kind"] != "assessment" or rec["hypothesis"] != hypothesis
                    or rec["verdict"] != "OPPOSES" or rec["qualification"] != "PROTOCOL_VERIFIED"):
                continue
            bid = rec.get("binding")
            binding = by_id.get(bid) if isinstance(bid, str) else None
            if binding is not None and (metric_contract is not None or (baseline is not None and candidate is not None)):
                opp_mc = binding.get("metric_contract") or {}
                opp_in = binding.get("inputs") or {}
                opp_name = opp_mc.get("name")
                opp_base = opp_in.get("baseline")
                opp_cand = opp_in.get("candidate")
                if metric_contract is not None and isinstance(opp_name, str):
                    if opp_name != metric_contract.get("name"):
                        related.append({"id": rec["id"], "reason": "DIFFERENT_METRIC", "metric": opp_name})
                        continue
                    if (opp_mc.get("unit") != metric_contract.get("unit")
                            or opp_mc.get("direction") != metric_contract.get("direction")
                            or opp_mc.get("aggregation") != metric_contract.get("aggregation")):
                        related.append({"id": rec["id"], "reason": "DIFFERENT_METRIC_CONTRACT", "metric": opp_name})
                        continue
                if (baseline is not None and candidate is not None
                        and isinstance(opp_base, str) and isinstance(opp_cand, str)
                        and (opp_base != baseline or opp_cand != candidate)):
                    related.append({"id": rec["id"], "reason": "DIFFERENT_CANDIDATE_OR_BASELINE",
                                    "metric": opp_name})
                    continue
                direct.append(rec["id"])
            else:
                # Cannot prove non-applicability (unbound opposition or unbound prose claim) -> conservative
                direct.append(rec["id"])
                unresolved_app.append(rec["id"])
        if opp_records is not None:
            return direct, related, unresolved_app
        return sorted(direct), sorted(related, key=lambda item: str(item["id"])), sorted(unresolved_app)

    @staticmethod
    def _unaddressed_oppositions(records: list[dict[str, Any]], hypothesis: str,
                                 acknowledged: set[str]) -> list[str]:
        direct, _, _ = Discovery._classify_oppositions(records, hypothesis)
        return sorted(item for item in direct if item not in acknowledged)

    def _hypothesis(self, question: str, hypothesis: str) -> None:
        with self.ledger.transaction(write=False) as db:
            if not db.execute("SELECT 1 FROM hypotheses WHERE id=? AND question=?", (hypothesis, question)).fetchone():
                raise RIError("plan must reference a hypothesis for the same question")

    def _find(self, question: str, identifier: str, kind: str) -> dict[str, Any]:
        for item in self.records(question):
            if item["id"] == identifier and item["kind"] == kind:
                return item
        raise RIError(f"unknown {kind} for this research question")

    @staticmethod
    def _find_in_records(by_id: dict[str, dict[str, Any]], identifier: str, kind: str) -> dict[str, Any]:
        item = by_id.get(identifier)
        if item is not None and item["kind"] == kind:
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
        raw = canonical(["discovery-v1", question, kind, payload]).encode()
        if kind in {"source_snapshot", "review_packet", "verified_review"}:
            identifier = self._private_asset(db, raw)
        else:
            identifier = self.ledger._put(db, raw)
            Campaigns._classify(db, identifier, list(Sensitivity).index(Sensitivity.PUBLIC))
        db.execute("INSERT INTO discovery_records VALUES (?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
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
    obs_metric = observation.get("metric_contract")
    if obs_metric is not None and (rules.get("unit") is not None or rules.get("direction") is not None):
        if (obs_metric["name"] != rules["metric"]
                or obs_metric["unit"] != rules.get("unit")
                or obs_metric["direction"] != rules.get("direction")
                or obs_metric["aggregation"] != rules.get("aggregation", "min_paired_signed_effect")):
            raise RIError("observation metric contract does not match the validation contract")
    aggregation = rules.get("aggregation", "min_paired_signed_effect")
    if aggregation == "mean_paired_signed_effect":
        if effects["mean"] >= rules["support_at_least"]:
            return "SUPPORTS"
        if effects["mean"] <= rules["oppose_at_most"]:
            return "OPPOSES"
        return "INCONCLUSIVE"
    if aggregation == "median_paired_signed_effect":
        if effects["median"] >= rules["support_at_least"]:
            return "SUPPORTS"
        if effects["median"] <= rules["oppose_at_most"]:
            return "OPPOSES"
        return "INCONCLUSIVE"
    if effects["min"] >= rules["support_at_least"]:
        return "SUPPORTS"
    if effects["max"] <= rules["oppose_at_most"]:
        return "OPPOSES"
    return "INCONCLUSIVE"
