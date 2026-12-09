"""Evidence-linked research decisions without a resident Agent or model dependency."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import secrets
import sqlite3
from typing import Any
from urllib.parse import urlsplit

from .contracts import (AGGREGATIONS, QUANTIFIER_FOR_AGGREGATION, RIError, canonical, digest,
                        from_json, identity, integer, number)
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

    def source_snapshot(self, question: str, literature: str, content: bytes, *,
                        source_provenance: str = "OPERATOR_SUPPLIED",
                        retrieval: dict[str, Any] | None = None) -> str:
        source = self._find(question, literature, "literature")
        if not content.strip():
            raise RIError("retrieved source content is empty")
        if source_provenance not in {"OPERATOR_SUPPLIED", "RETRIEVAL_RECEIPT_RECORDED"}:
            raise RIError("unknown source snapshot provenance")
        if source_provenance == "RETRIEVAL_RECEIPT_RECORDED":
            if (not isinstance(retrieval, dict)
                    or not {"retrieved_at", "tool", "status"}.issubset(retrieval)):
                raise RIError("retrieval receipt requires retrieved_at, tool and status")
            authenticity = "UNVERIFIED_RETRIEVAL_METADATA"
        else:
            if retrieval is not None:
                raise RIError("operator-supplied snapshot cannot carry an unverified retrieval receipt")
            authenticity = "OPERATOR_SUPPLIED_ONLY"
        with self.ledger.transaction() as db:
            artifact = self._private_asset(db, content)
            payload: dict[str, Any] = {
                "literature": literature, "source": source["source"], "artifact": artifact,
                "stage": "RETRIEVED", "source_provenance": source_provenance,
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
        }, (snapshot,))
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
        return self._add(question, "plan", payload)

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
        """Mechanically verify a bounded structured empirical proposition against frozen evidence."""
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
        oppose_records = []
        for identifier in sorted(set(supports)):
            rec = self._find(question, identifier, "assessment")
            if rec["verdict"] != "SUPPORTS" or rec["qualification"] != "PROTOCOL_VERIFIED":
                raise RIError("proposition supports must be PROTOCOL_VERIFIED supporting assessments")
            if rec["hypothesis"] != spec.hypothesis:
                raise RIError("proposition support does not match its hypothesis")
            support_records.append(rec)
        for identifier in sorted(set(opposes)):
            rec = self._find(question, identifier, "assessment")
            if rec["verdict"] != "OPPOSES" or rec["qualification"] != "PROTOCOL_VERIFIED":
                raise RIError("proposition oppositions must be PROTOCOL_VERIFIED opposing assessments")
            if rec["hypothesis"] != spec.hypothesis:
                raise RIError("proposition opposition does not match its hypothesis")
            oppose_records.append(rec)
        expected_metric = {"name": required(spec.metric), "unit": required(spec.unit),
                           "direction": spec.direction, "aggregation": spec.aggregation}
        observed_population: set[str] = set()
        min_support_threshold: float | None = None
        sealed_holdout_verified = False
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
                pop_key = binding.get("split_id") or binding["inputs"]["dataset"]
                observed_population.add(str(pop_key))
                rule_threshold = float(binding["validation"]["support_at_least"])
                min_support_threshold = (rule_threshold if min_support_threshold is None
                                         else min(min_support_threshold, rule_threshold))
                if binding.get("purpose") == DataPurpose.FINAL_HOLDOUT and binding.get("split_id"):
                    split_row = db.execute("SELECT sealed FROM frozen_splits WHERE id=?",
                                           (binding["split_id"],)).fetchone()
                    if split_row is not None and int(split_row["sealed"]) == 1:
                        sealed_holdout_verified = True
                for obs_id in rec["evidence"]:
                    obs = by_id[obs_id]
                    if obs.get("qualification") == "RECEIPT_VERIFIED":
                        reproduction.append({field: obs[field] for field in ("trial", "run", "locator")})
        if tuple(sorted(observed_population)) != declared_population:
            raise RIError("proposition population does not match the evaluated splits or datasets")
        if min_support_threshold is None or threshold > min_support_threshold:
            raise RIError("proposition threshold exceeds the frozen supporting contract")
        unaddressed = self._unaddressed_oppositions(records, spec.hypothesis, set(opposes))
        qualification = "CONTESTED" if unaddressed else "PROTOCOL_SUPPORTED"
        payload = {
            "hypothesis": spec.hypothesis, "metric": expected_metric["name"], "unit": expected_metric["unit"],
            "direction": spec.direction, "aggregation": spec.aggregation, "quantifier": spec.quantifier,
            "baseline": spec.baseline, "candidate": spec.candidate,
            "population": list(declared_population), "threshold": threshold,
            "scope_bounds": list(scope_bounds), "excluded_conditions": list(excluded),
            "supports": sorted(set(supports)), "opposes": sorted(set(opposes)),
            "unaddressed_oppositions": unaddressed,
            "sealed_holdout_verified": sealed_holdout_verified,
            "reproduction": reproduction, "qualification": qualification,
        }
        return self._add(question, "proposition", payload, (*supports, *opposes))

    def claim(self, question: str, author: str, statement: str, scope: str,
              supports: list[str], opposes: list[str], *, assumptions: tuple[str, ...] = (),
              open_questions: tuple[str, ...] = (), author_session: str | None = None,
              proposition: str | None = None, excluded_conditions: tuple[str, ...] = ()) -> str:
        if not supports or set(supports) & set(opposes):
            raise RIError("claim requires non-overlapping evidence references and positive support")
        records = self.records(question)
        assessments = []
        for identifier, verdict in [(item, "SUPPORTS") for item in supports] + [(item, "OPPOSES") for item in opposes]:
            record = self._find(question, identifier, "assessment")
            if record["verdict"] != verdict:
                raise RIError("claim reference contradicts its evidence role")
            assessments.append(record)
        hypotheses = {item["hypothesis"] for item in assessments}
        qualified_assessments = (len(hypotheses) == 1
                                 and all(item["qualification"] == "PROTOCOL_VERIFIED" for item in assessments))
        unaddressed: list[str] = []
        if len(hypotheses) == 1:
            unaddressed = self._unaddressed_oppositions(records, next(iter(hypotheses)), set(opposes))
        prop_qualification = "UNBOUND"
        dependencies: list[str] = [*supports, *opposes]
        if proposition is not None:
            prop_record = self._find(question, proposition, "proposition")
            if (len(hypotheses) != 1 or prop_record["hypothesis"] != next(iter(hypotheses))
                    or set(prop_record["supports"]) != set(supports)
                    or not set(prop_record["opposes"]).issubset(set(opposes))):
                raise RIError("claim evidence does not match the linked empirical proposition")
            prop_qualification = "CONTESTED" if unaddressed else str(prop_record["qualification"])
            dependencies.append(proposition)
            qualification = ("BOUND_INTERPRETATION"
                             if prop_qualification == "PROTOCOL_SUPPORTED" and not unaddressed
                             else "CONTESTED_INTERPRETATION")
        elif qualified_assessments:
            qualification = "CONTESTED_INTERPRETATION" if unaddressed else "PROSE_UNBOUND"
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
        source = self._find(question, claim, "claim")
        state = self.claim_states(question)[claim]
        records = self.records(question)
        counterexamples = [r for r in records if r["kind"] == "counterexample"
                           and r["id"] in state["unresolved_counterexamples"]]
        serialized_material = canonical(material)
        covered_opps = {ce["assessment"] for ce in counterexamples
                        if ce["id"] in serialized_material or ce["assessment"] in serialized_material}
        missing_ce = [ce["id"] for ce in counterexamples
                      if ce["id"] not in serialized_material and ce["assessment"] not in serialized_material]
        missing_opp = [opp for opp in state["unaddressed_oppositions"]
                       if opp not in serialized_material and opp not in covered_opps]
        missing = sorted(set(missing_ce + missing_opp))
        if require_complete and missing:
            raise RIError("review packet omits recorded counterexamples or unaddressed oppositions")
        material_complete = not missing
        ledger_evidence = {
            "claim_status": state["status"],
            "proposition": source.get("proposition"),
            "proposition_qualification": source.get("proposition_qualification"),
            "supports": source["supports"],
            "opposes": source["opposes"],
            "unresolved_counterexamples": state["unresolved_counterexamples"],
            "unaddressed_oppositions": state["unaddressed_oppositions"],
        }
        packet = {
            "nonce": secrets.token_hex(24), "statement": source["statement"], "scope": source["scope"],
            "assumptions": source.get("assumptions", []), "ledger_evidence": ledger_evidence,
            "material": material,
        }
        with self.ledger.transaction() as db:
            packet_artifact = self._private_asset(db, canonical(packet).encode())
            deps = (claim, packet_artifact, *source["supports"], *source["opposes"],
                    *state["unresolved_counterexamples"], *material_artifacts)
            request = self._write_record(db, question, "review_packet", {
                "claim": claim, "packet_sha256": identity(packet), "packet_artifact": packet_artifact,
                "nonce": packet["nonce"], "material_complete": material_complete,
                "missing_counterexamples": missing,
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
                "session": session, "trace": artifact,
                "trace_origin": trace_origin,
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
        before = self._find(question, original, "claim")
        after = self._find(question, revised, "claim")
        resolved_ids = tuple(sorted(set(resolved_counterexamples or (counterexample,))))
        if counterexample not in resolved_ids:
            resolved_ids = tuple(sorted({*resolved_ids, counterexample}))
        cases = [self._find(question, cid, "counterexample") for cid in resolved_ids]
        if (before["scope"].strip().lower() == after["scope"].strip().lower()
                or before["author"] != after["author"]):
            raise RIError("claim revision must meaningfully change scope under the same author")
        for case in cases:
            if case["claim"] != original or case["assessment"] not in after["opposes"]:
                raise RIError("claim revision must change scope and account for its counterexample")
        if before.get("proposition"):
            if not after.get("proposition"):
                raise RIError("revising a proposition-bound claim requires a revised empirical proposition")
            before_prop = self._find(question, before["proposition"], "proposition")
            after_prop = self._find(question, after["proposition"], "proposition")
            narrowed = (set(after_prop.get("excluded_conditions", [])) > set(before_prop.get("excluded_conditions", []))
                        or set(after_prop["scope_bounds"]) < set(before_prop["scope_bounds"]))
            if not narrowed:
                raise RIError("revised proposition must narrow scope bounds or add excluded conditions")
        records = self.records(question)
        order = [record["id"] for record in records if record["kind"] == "claim"]
        if order.index(revised) <= order.index(original):
            raise RIError("claim revision must reference a newer claim")
        state_before = self.claim_states(question)[original]
        remaining = sorted(set(state_before["unresolved_counterexamples"]) - set(resolved_ids))
        return self._add(question, "claim_revision", {
            "original": original, "revised": revised,
            "counterexample": counterexample,
            "resolved_counterexamples": list(resolved_ids),
            "remaining_counterexamples": remaining,
            "resolution": required(resolution),
        }, (original, revised, *resolved_ids))

    def claim_states(self, question: str) -> dict[str, dict[str, Any]]:
        """Derive authoritative ACTIVE / CONTESTED / SUPERSEDED lifecycle state for every claim."""
        records = self.records(question)
        claims = [r for r in records if r["kind"] == "claim"]
        revisions = [r for r in records if r["kind"] == "claim_revision"]
        counterexamples = [r for r in records if r["kind"] == "counterexample"]
        superseded_by: dict[str, str] = {}
        inherited_unresolved: dict[str, set[str]] = {c["id"]: set() for c in claims}
        direct_ce: dict[str, set[str]] = {c["id"]: set() for c in claims}
        for ce in counterexamples:
            if ce["claim"] in direct_ce:
                direct_ce[ce["claim"]].add(ce["id"])
        resolved_by_rev: dict[str, set[str]] = {c["id"]: set() for c in claims}
        for rev in revisions:
            orig, new = rev["original"], rev["revised"]
            superseded_by[orig] = new
            resolved = set(rev.get("resolved_counterexamples") or [rev["counterexample"]])
            resolved_by_rev[orig].update(resolved)
            still_open = (direct_ce.get(orig, set()) | inherited_unresolved.get(orig, set())) - resolved
            if new in inherited_unresolved:
                inherited_unresolved[new].update(still_open)
        states: dict[str, dict[str, Any]] = {}
        for claim in claims:
            cid = claim["id"]
            assessments = [r for r in records if r["kind"] == "assessment"
                           and r["id"] in (*claim["supports"], *claim["opposes"])]
            hypotheses = {r["hypothesis"] for r in assessments}
            unaddressed = (self._unaddressed_oppositions(records, next(iter(hypotheses)), set(claim["opposes"]))
                           if len(hypotheses) == 1 else [])
            unresolved = sorted((direct_ce[cid] | inherited_unresolved[cid]) - resolved_by_rev[cid])
            if cid in superseded_by:
                status = "SUPERSEDED"
            elif unresolved or unaddressed:
                status = "CONTESTED"
            else:
                status = "ACTIVE"
            states[cid] = {
                "id": cid, "status": status, "superseded_by": superseded_by.get(cid),
                "unresolved_counterexamples": unresolved,
                "unaddressed_oppositions": unaddressed,
                "qualification": claim["qualification"],
                "proposition": claim.get("proposition"),
                "proposition_qualification": claim.get("proposition_qualification"),
                "narrative_qualification": claim.get("narrative_qualification", "UNREVIEWED_PROSE"),
            }
        return states

    def export_bundle(self, question: str, *, audience: str = "operator",
                      public_only: bool = False) -> dict[str, Any]:
        """Export an audience-checked research summary that never presents superseded claims as active."""
        if audience not in {"operator", "public"}:
            raise RIError("audience must be operator or public")
        records = self.records(question)
        states = self.claim_states(question)
        redacted = 0
        if audience == "public":
            with self.ledger.transaction(write=False) as db:
                filtered = []
                for rec in records:
                    if rec["kind"] in {"source_snapshot", "review_packet", "verified_review"}:
                        if public_only:
                            redacted += 1
                            continue
                        raise RIError("public export blocked by private source or review trace records")
                    rank = Campaigns._artifact_rank(db, rec["id"])
                    if rank is not None and rank > 0:
                        if public_only:
                            redacted += 1
                            continue
                        raise RIError("public export blocked by non-public or holdout dependencies")
                    filtered.append(rec)
                records = filtered
        claims_by_id = {r["id"]: r for r in records if r["kind"] == "claim"}
        active, contested, superseded = [], [], []
        for cid, st in states.items():
            if cid not in claims_by_id:
                continue
            item = {**claims_by_id[cid], "lifecycle": st}
            if st["status"] == "ACTIVE":
                active.append(item)
            elif st["status"] == "CONTESTED":
                contested.append(item)
            else:
                superseded.append(item)
        return {
            "question": question, "audience": audience,
            "redacted_private_records": redacted,
            "propositions": [r for r in records if r["kind"] == "proposition"],
            "active_claims": active, "contested_claims": contested, "superseded_claims": superseded,
            "counterexamples": [r for r in records if r["kind"] == "counterexample"],
            "formal_identities": [r for r in records if r["kind"] == "formal_identity"],
            "literature": [r for r in records if r["kind"] == "literature"],
            "plans": self.plan_states(question),
        }

    @staticmethod
    def _unaddressed_oppositions(records: list[dict[str, Any]], hypothesis: str,
                                 acknowledged: set[str]) -> list[str]:
        return sorted(
            r["id"] for r in records
            if r["kind"] == "assessment" and r["hypothesis"] == hypothesis
            and r["verdict"] == "OPPOSES" and r["qualification"] == "PROTOCOL_VERIFIED"
            and r["id"] not in acknowledged
        )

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
        raw = canonical(["discovery-v1", question, kind, payload]).encode()
        if kind in {"source_snapshot", "review_packet", "verified_review"}:
            identifier = self._private_asset(db, raw)
        else:
            identifier = self.ledger._put(db, raw)
            Campaigns._classify(db, identifier, list(Sensitivity).index(Sensitivity.PUBLIC))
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
