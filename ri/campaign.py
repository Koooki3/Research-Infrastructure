"""Frozen, budgeted research campaigns sharing RI's existing artifact ledger."""
from __future__ import annotations

import hmac
import secrets
import sqlite3
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any, cast

from .contracts import Decision, MetricContract, Protocol, RIError, canonical, digest, from_json, identity, integer
from .execution_contract import environment_id, evaluator_contract
from .ledger import Ledger, required
from .receipts import open_receipt, run_identity, validate_key, verified_decision

SCHEMA = {
    "campaigns": """(id TEXT PRIMARY KEY, hypothesis TEXT NOT NULL REFERENCES hypotheses,
        protocol TEXT NOT NULL, protocol_id TEXT NOT NULL, evaluator TEXT NOT NULL REFERENCES artifacts,
        dataset TEXT NOT NULL REFERENCES artifacts, initial TEXT NOT NULL REFERENCES artifacts,
        authority TEXT NOT NULL, budget_ms INTEGER NOT NULL CHECK (budget_ms > 0),
        deadline INTEGER NOT NULL, parent TEXT REFERENCES campaigns, reason TEXT NOT NULL,
        sensitivity TEXT NOT NULL CHECK (sensitivity IN ('PUBLIC','PRIVATE','RESTRICTED','SECRET')),
        execution_contract TEXT NOT NULL, search_environment TEXT NOT NULL)""",
    "campaign_proposals": """(id TEXT PRIMARY KEY, campaign TEXT NOT NULL REFERENCES campaigns,
        baseline TEXT NOT NULL REFERENCES artifacts, candidate TEXT NOT NULL REFERENCES artifacts,
        rationale TEXT NOT NULL, CHECK (baseline <> candidate))""",
    "campaign_runs": """(id TEXT PRIMARY KEY, trial TEXT NOT NULL REFERENCES campaign_proposals,
        generation INTEGER NOT NULL, mode TEXT NOT NULL CHECK (mode IN ('search','reproduction')),
        original TEXT REFERENCES campaign_runs, worker TEXT NOT NULL, token TEXT NOT NULL UNIQUE,
        execution TEXT NOT NULL, expires REAL NOT NULL, reserved_ms INTEGER NOT NULL CHECK (reserved_ms > 0),
        UNIQUE (trial, generation))""",
    "campaign_settlements": """(run TEXT PRIMARY KEY REFERENCES campaign_runs,
        charged_ms INTEGER NOT NULL CHECK (charged_ms >= 0), receipt TEXT REFERENCES artifacts,
        decision TEXT NOT NULL, disposition TEXT NOT NULL)""",
    "campaign_promotions": """(campaign TEXT NOT NULL REFERENCES campaigns, sequence INTEGER NOT NULL,
        run TEXT NOT NULL UNIQUE REFERENCES campaign_runs, before TEXT NOT NULL REFERENCES artifacts,
        after TEXT NOT NULL REFERENCES artifacts, PRIMARY KEY (campaign, sequence))""",
    "campaign_stops": """(campaign TEXT PRIMARY KEY REFERENCES campaigns, reason TEXT NOT NULL)""",
    "campaign_engineering": """(trial TEXT NOT NULL REFERENCES campaign_proposals,
        receipt TEXT NOT NULL REFERENCES artifacts, PRIMARY KEY (trial, receipt))""",
    "campaign_late_receipts": """(run TEXT PRIMARY KEY REFERENCES campaign_runs,
        receipt TEXT NOT NULL REFERENCES artifacts, observed_ms INTEGER NOT NULL)""",
    "research_grants": """(id TEXT PRIMARY KEY, authority TEXT NOT NULL, budget_ms INTEGER NOT NULL,
        deadline INTEGER NOT NULL, purpose TEXT NOT NULL)""",
    "research_grant_amendments": """(id TEXT PRIMARY KEY, grant_id TEXT NOT NULL REFERENCES research_grants,
        budget_ms INTEGER NOT NULL, deadline INTEGER NOT NULL, reason TEXT NOT NULL)""",
    "hypothesis_grants": """(hypothesis TEXT PRIMARY KEY REFERENCES hypotheses,
        grant_id TEXT NOT NULL REFERENCES research_grants)""",
    "proposal_revisions": """(trial TEXT PRIMARY KEY REFERENCES campaign_proposals,
        sequence INTEGER NOT NULL CHECK(sequence>=0))""",
    "campaign_data_purposes": """(campaign TEXT PRIMARY KEY REFERENCES campaigns,
        purpose TEXT NOT NULL CHECK(purpose IN ('SEARCH','VALIDATION','FINAL_HOLDOUT')))""",
    "grant_data_roles": """(grant_id TEXT NOT NULL REFERENCES research_grants,
        dataset TEXT NOT NULL REFERENCES artifacts, purpose TEXT NOT NULL,
        PRIMARY KEY(grant_id, dataset))""",
    "grant_seed_roles": """(grant_id TEXT NOT NULL REFERENCES research_grants,
        seed INTEGER NOT NULL, purpose TEXT NOT NULL, PRIMARY KEY(grant_id, seed))""",
    "artifact_sensitivity": """(artifact TEXT NOT NULL REFERENCES artifacts,
        rank INTEGER NOT NULL CHECK(rank BETWEEN 0 AND 3), PRIMARY KEY(artifact, rank))""",
    "campaign_run_times": """(run TEXT PRIMARY KEY REFERENCES campaign_runs,
        settled_at REAL NOT NULL, promotion_recorded_at REAL)""",
    "campaign_git_policies": """(campaign TEXT PRIMARY KEY REFERENCES campaigns,
        base TEXT NOT NULL, path TEXT NOT NULL, provider TEXT NOT NULL)""",
    "git_candidate_approvals": """(trial TEXT PRIMARY KEY REFERENCES campaign_proposals,
        receipt TEXT NOT NULL REFERENCES artifacts, signature TEXT NOT NULL)""",
    "final_evaluation_authorizations": """(question TEXT PRIMARY KEY REFERENCES questions,
        split TEXT NOT NULL UNIQUE, trial TEXT NOT NULL UNIQUE REFERENCES campaign_proposals,
        policy TEXT NOT NULL, id TEXT NOT NULL UNIQUE)""",
    "final_evaluation_access": """(authorization TEXT PRIMARY KEY REFERENCES final_evaluation_authorizations(id),
        run TEXT NOT NULL UNIQUE REFERENCES campaign_runs)""",
    "artifact_dependencies": """(derived TEXT NOT NULL REFERENCES artifacts,
        source TEXT NOT NULL REFERENCES artifacts, CHECK(derived<>source), PRIMARY KEY(derived, source))""",
    "campaign_metric_contracts": """(campaign TEXT PRIMARY KEY REFERENCES campaigns,
        name TEXT NOT NULL, unit TEXT NOT NULL,
        direction TEXT NOT NULL CHECK(direction IN ('min','max')),
        aggregation TEXT NOT NULL CHECK(aggregation IN
            ('min_paired_signed_effect','mean_paired_signed_effect','median_paired_signed_effect')))""",
    "frozen_splits": """(id TEXT PRIMARY KEY, family TEXT NOT NULL, split_name TEXT NOT NULL,
        dataset TEXT NOT NULL REFERENCES artifacts, seeds TEXT NOT NULL, sample_ids TEXT,
        generator TEXT, authority TEXT NOT NULL, sealed INTEGER NOT NULL CHECK(sealed IN (0,1)))""",
    "campaign_splits": """(campaign TEXT PRIMARY KEY REFERENCES campaigns,
        split_id TEXT NOT NULL REFERENCES frozen_splits)""",
    "final_authorization_revocations": """(authorization TEXT PRIMARY KEY,
        reason TEXT NOT NULL, revoked_at REAL NOT NULL)""",
    "confirmatory_authorizations": """(id TEXT PRIMARY KEY, question TEXT NOT NULL REFERENCES questions,
        split_id TEXT NOT NULL UNIQUE REFERENCES frozen_splits,
        trial TEXT NOT NULL UNIQUE REFERENCES campaign_proposals,
        policy TEXT NOT NULL, study_version INTEGER NOT NULL CHECK(study_version >= 1),
        rationale TEXT NOT NULL)""",
    "confirmatory_access": """(authorization TEXT PRIMARY KEY REFERENCES confirmatory_authorizations(id),
        run TEXT NOT NULL UNIQUE REFERENCES campaign_runs)""",
    "campaign_public_feedback": """(run TEXT PRIMARY KEY REFERENCES campaign_runs,
        campaign TEXT NOT NULL REFERENCES campaigns, trial TEXT NOT NULL REFERENCES campaign_proposals,
        artifact TEXT NOT NULL REFERENCES artifacts)""",
    "question_visibility": """(question TEXT PRIMARY KEY REFERENCES questions,
        visibility TEXT NOT NULL CHECK(visibility IN ('PUBLIC','PRIVATE')),
        authority TEXT NOT NULL)""",
    "split_exposure_modes": """(split_id TEXT PRIMARY KEY REFERENCES frozen_splits,
        exposure_mode TEXT NOT NULL CHECK(exposure_mode IN ('OPEN_REPLAY','OPERATOR_DECLARED_SEALED')))""",
    "agent_inbox": """(id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK(kind IN ('plan_proposal','candidate_proposal')),
        target TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL NOT NULL)""",
    "agent_inbox_decisions": """(proposal_id TEXT PRIMARY KEY REFERENCES agent_inbox(id),
        decision TEXT NOT NULL CHECK(decision IN ('ACCEPTED','REJECTED')),
        reason TEXT NOT NULL, accepted_id TEXT, decided_at REAL NOT NULL)""",
    "question_visibility_events": """(seq INTEGER PRIMARY KEY AUTOINCREMENT,
        question TEXT NOT NULL REFERENCES questions,
        visibility TEXT NOT NULL CHECK(visibility IN ('PUBLIC','PRIVATE')),
        authority TEXT NOT NULL, reason TEXT NOT NULL, changed_at REAL NOT NULL)""",
    "agent_inbox_public_notes": """(proposal_id TEXT PRIMARY KEY REFERENCES agent_inbox(id),
        public_note TEXT NOT NULL)""",
}

EXPOSURE_MODES = ("OPEN_REPLAY", "OPERATOR_DECLARED_SEALED")
MAX_PENDING_INBOX = 32


class Sensitivity(StrEnum):
    PUBLIC = "PUBLIC"
    PRIVATE = "PRIVATE"
    RESTRICTED = "RESTRICTED"
    SECRET = "SECRET"


class DataPurpose(StrEnum):
    SEARCH = "SEARCH"
    VALIDATION = "VALIDATION"
    FINAL_HOLDOUT = "FINAL_HOLDOUT"


class SearchRunChanged(RIError):
    """The trial's search history advanced after the caller inspected it."""


@dataclass(frozen=True)
class RunLease:
    run: str
    trial: str
    generation: int
    token: str


@dataclass(frozen=True)
class RunInputs:
    campaign: str
    protocol: Protocol
    hashes: dict[str, str]
    artifacts: dict[str, bytes]
    git_provider: dict[str, str] | None = None


class Campaigns:
    def __init__(self, ledger: Ledger):
        self.ledger = ledger

    def initialize(self) -> None:
        """Install an additive schema without rewriting v0.1-v0.5.1 rows or evidence."""
        with self.ledger.transaction() as db:
            if db.execute("PRAGMA user_version").fetchone()[0] == 5:
                return
            for table, columns in SCHEMA.items():
                db.execute(f"CREATE TABLE IF NOT EXISTS {table} {columns}")
                for op in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_{op} BEFORE {op} ON {table}
                                   BEGIN SELECT RAISE(ABORT, 'append-only campaign record'); END""")
            db.execute("CREATE INDEX IF NOT EXISTS campaign_proposal_campaign ON campaign_proposals(campaign)")
            db.execute("CREATE INDEX IF NOT EXISTS campaign_runs_trial_mode_gen ON campaign_runs(trial, mode, generation)")
            db.execute("CREATE INDEX IF NOT EXISTS agent_inbox_target ON agent_inbox(target)")
            db.execute("PRAGMA user_version = 5")

    def set_question_visibility(self, question: str, key: bytes, visibility: Sensitivity, *,
                                reason: str = "operator classification") -> dict[str, str]:
        """Classify or revoke a question's PUBLIC/PRIVATE visibility under verified authority."""
        self.initialize()
        authority = validate_key(key)
        vis = Sensitivity(visibility)
        reason = required(reason)
        if vis not in (Sensitivity.PUBLIC, Sensitivity.PRIVATE):
            raise RIError("question visibility must be PUBLIC or PRIVATE")
        with self.ledger.transaction() as db:
            if not db.execute("SELECT 1 FROM questions WHERE id=?", (question,)).fetchone():
                raise RIError("unknown research question")
            self._verify_question_authority(db, question, authority)
            current_vis, _ = self._question_visibility_state(db, question)
            if current_vis == vis:
                return {"question": question, "visibility": str(vis)}
            db.execute("INSERT INTO question_visibility VALUES (?, ?, ?) ON CONFLICT(question) DO NOTHING",
                       (question, vis, authority))
            db.execute("INSERT INTO question_visibility_events(question, visibility, authority, reason, changed_at) "
                       "VALUES (?, ?, ?, ?, ?)", (question, vis, authority, reason, self.ledger.clock()))
            return {"question": question, "visibility": str(vis)}

    @staticmethod
    def _verify_question_authority(db: sqlite3.Connection, question: str, authority: str) -> None:
        _, existing_auth = Campaigns._question_visibility_state(db, question)
        if existing_auth is not None and not hmac.compare_digest(existing_auth, authority):
            raise RIError("incorrect research authority")
        if has_table(db, "hypothesis_grants"):
            for row in db.execute("""SELECT DISTINCT g.authority FROM research_grants g
                JOIN hypothesis_grants hg ON hg.grant_id=g.id
                JOIN hypotheses h ON h.id=hg.hypothesis WHERE h.question=?""", (question,)):
                if not hmac.compare_digest(row["authority"], authority):
                    raise RIError("incorrect research authority")
        if has_table(db, "campaigns"):
            for row in db.execute("""SELECT DISTINCT c.authority FROM campaigns c
                JOIN hypotheses h ON h.id=c.hypothesis WHERE h.question=?""", (question,)):
                if not hmac.compare_digest(row["authority"], authority):
                    raise RIError("incorrect research authority")

    @staticmethod
    def _question_visibility_state(db: sqlite3.Connection, question: str) -> tuple[str | None, str | None]:
        if has_table(db, "question_visibility_events"):
            ev = db.execute("""SELECT visibility, authority FROM question_visibility_events
                WHERE question=? ORDER BY seq DESC LIMIT 1""", (question,)).fetchone()
            if ev is not None:
                return str(ev["visibility"]), str(ev["authority"])
        if has_table(db, "question_visibility"):
            row = db.execute("SELECT visibility, authority FROM question_visibility WHERE question=?",
                             (question,)).fetchone()
            if row is not None:
                return str(row["visibility"]), str(row["authority"])
        return None, None

    @staticmethod
    def _is_question_public(db: sqlite3.Connection, question: str) -> bool:
        vis, _ = Campaigns._question_visibility_state(db, question)
        return vis == Sensitivity.PUBLIC

    def register_split(self, key: bytes, *, family: str, split_name: str, dataset: bytes,
                       seeds: tuple[int, ...], sample_ids: tuple[str, ...] | None = None,
                       generator: str | None = None, sealed: bool = True,
                       exposure_mode: str | None = None) -> str:
        """Freeze an operator-owned dataset/generator/sample split identity."""
        self.initialize()
        authority = validate_key(key)
        family = required(family)
        split_name = required(split_name)
        from_json(dataset)
        if not 2 <= len(seeds) <= 64:
            raise RIError("provide 2 to 64 distinct seeds")
        parsed_seeds = tuple(sorted(integer(seed, 0, 2**32 - 1) for seed in seeds))
        if len(set(parsed_seeds)) != len(parsed_seeds):
            raise RIError("seeds must be distinct")
        parsed_samples: tuple[str, ...] | None = None
        if sample_ids is not None:
            cleaned = tuple(sorted(required(item) for item in sample_ids))
            if not cleaned or len(set(cleaned)) != len(cleaned):
                raise RIError("sample_ids must be non-empty and distinct")
            parsed_samples = cleaned
        parsed_generator = None if generator is None else required(generator)
        resolved_mode = exposure_mode or ("OPERATOR_DECLARED_SEALED" if sealed else "OPEN_REPLAY")
        if resolved_mode not in EXPOSURE_MODES:
            raise RIError("unknown split exposure mode")
        if resolved_mode == "OPERATOR_DECLARED_SEALED" and not sealed:
            raise RIError("sealed exposure mode requires sealed=True")
        sealed_flag = 1 if sealed else 0
        with self.ledger.transaction() as db:
            data_id = self.ledger._put(db, dataset)
            if sealed:
                self._classify(db, data_id, list(Sensitivity).index(Sensitivity.RESTRICTED))
            split_id = identity(["frozen-split-v1", family, split_name, data_id, list(parsed_seeds),
                                 None if parsed_samples is None else list(parsed_samples),
                                 parsed_generator, sealed_flag])
            existing = db.execute("SELECT * FROM frozen_splits WHERE id=?", (split_id,)).fetchone()
            if existing is not None:
                if not hmac.compare_digest(existing["authority"], authority):
                    raise RIError("incorrect research authority")
                prev_mode = self._split_exposure_mode(db, split_id)
                if prev_mode is not None and prev_mode != resolved_mode:
                    raise RIError("split exposure mode is already frozen")
                return split_id
            canonical_data = canonical(from_json(dataset))
            for row in db.execute("SELECT * FROM frozen_splits"):
                other_seeds = tuple(from_json(row["seeds"]))
                other_samples = None if row["sample_ids"] is None else tuple(from_json(row["sample_ids"]))
                other_data = canonical(from_json(self.ledger._read(db, row["dataset"])))
                seed_overlap = not set(parsed_seeds).isdisjoint(other_seeds)
                if row["family"] == family and seed_overlap:
                    raise RIError("split overlaps an already registered split in the same family")
                if parsed_generator is not None and row["generator"] == parsed_generator and seed_overlap:
                    raise RIError("split overlaps an already registered split with the same generator")
                if (parsed_samples is not None and other_samples is not None
                        and not set(parsed_samples).isdisjoint(other_samples)):
                    raise RIError("split overlaps already registered sample identifiers")
                if other_data == canonical_data and seed_overlap:
                    raise RIError("split overlaps an already registered dataset and seed manifest")
            if resolved_mode == "OPERATOR_DECLARED_SEALED":
                for row in db.execute("SELECT dataset, protocol, sensitivity FROM campaigns"):
                    c_seeds = Protocol.parse(from_json(row["protocol"])).seeds
                    c_data = canonical(from_json(self.ledger._read(db, row["dataset"])))
                    if (row["sensitivity"] == Sensitivity.PUBLIC
                            and c_data == canonical_data and not set(parsed_seeds).isdisjoint(c_seeds)):
                        raise RIError("previously public dataset and seeds cannot be relabeled as sealed")
            db.execute("INSERT INTO frozen_splits VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (split_id, family, split_name, data_id, canonical(list(parsed_seeds)),
                        None if parsed_samples is None else canonical(list(parsed_samples)),
                        parsed_generator, authority, sealed_flag))
            db.execute("INSERT INTO split_exposure_modes VALUES (?, ?)", (split_id, resolved_mode))
            return split_id

    @staticmethod
    def _split_exposure_mode(db: sqlite3.Connection, split_id: str) -> str | None:
        if not has_table(db, "split_exposure_modes"):
            return None
        row = db.execute("SELECT exposure_mode FROM split_exposure_modes WHERE split_id=?", (split_id,)).fetchone()
        return None if row is None else str(row["exposure_mode"])

    def authorize(self, key: bytes, *, budget_ms: int, deadline: int, purpose: str) -> str:
        """Create an operator-owned resource account; proposals never carry this credential."""
        self.initialize()
        with self.ledger.transaction() as db:
            return self._authorize(db, validate_key(key), integer(budget_ms, 1, 86_400_000),
                                   integer(deadline, 1, 2**53 - 1), required(purpose))

    def _authorize(self, db: sqlite3.Connection, authority: str, budget: int, deadline: int,
                   purpose: str) -> str:
        terms = (authority, budget, deadline, purpose)
        if deadline <= self.ledger.clock():
            raise RIError("research grant deadline must be in the future")
        grant = identity(["research-grant-v1", *terms])
        db.execute("INSERT INTO research_grants VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
                   (grant, *terms))
        return grant

    def extend_grant(self, grant: str, key: bytes, *, budget_ms: int, deadline: int, reason: str) -> str:
        self.initialize()
        limit = integer(budget_ms, 1, 86_400_000)
        deadline = integer(deadline, 1, 2**53 - 1)
        reason = required(reason)
        event = identity(["grant-amendment-v1", grant, limit, deadline, reason])
        with self.ledger.transaction() as db:
            source = db.execute("SELECT * FROM research_grants WHERE id=?", (grant,)).fetchone()
            if source is None:
                raise RIError("unknown research grant")
            if not hmac.compare_digest(source["authority"], validate_key(key)):
                raise RIError("incorrect research authority")
            if db.execute("SELECT 1 FROM research_grant_amendments WHERE id=?", (event,)).fetchone():
                return event
            terms = self._grant_terms(db, source)
            if (limit < terms["budget_ms"] or deadline < terms["deadline"] or deadline <= self.ledger.clock()
                    or (limit, deadline) == (terms["budget_ms"], terms["deadline"])):
                raise RIError("grant amendment must explicitly increase the ceiling or extend the deadline")
            db.execute("INSERT INTO research_grant_amendments VALUES (?, ?, ?, ?, ?)",
                       (event, grant, limit, deadline, reason))
        return event

    def _attach_grant(self, db: sqlite3.Connection, hypothesis: str, authority: str,
                      limit: int, deadline: int, grant_id: str | None) -> None:
        linked = self._grant(db, hypothesis)
        if linked is not None:
            if grant_id is not None and grant_id != linked["id"]:
                raise RIError("hypothesis already has a frozen research grant")
            grant = linked
        else:
            if grant_id is None:
                # Existing trials and revisions join the same account, including historical charges.
                historical = db.execute("SELECT authority, budget_ms, deadline FROM campaigns "
                                        "WHERE hypothesis=? ORDER BY rowid LIMIT 1", (hypothesis,)).fetchone()
                if historical is not None:
                    if not hmac.compare_digest(authority, historical["authority"]):
                        raise RIError("incorrect original research authority")
                    limit, deadline = historical["budget_ms"], historical["deadline"]
                grant_id = self._authorize(db, authority, limit, deadline, f"implicit:{hypothesis}")
            grant = db.execute("SELECT * FROM research_grants WHERE id=?", (grant_id,)).fetchone()
            if grant is None:
                raise RIError("unknown research grant")
            db.execute("INSERT INTO hypothesis_grants VALUES (?, ?)", (hypothesis, grant_id))
            for previous in db.execute("SELECT id, dataset, protocol FROM campaigns WHERE hypothesis=?", (hypothesis,)):
                self._bind_data_role(db, grant_id, previous["dataset"], self._data_purpose(db, previous["id"]),
                                     Protocol.parse(from_json(previous["protocol"])).seeds)
        if not hmac.compare_digest(grant["authority"], authority):
            raise RIError("incorrect research authority")

    @staticmethod
    def _grant(db: sqlite3.Connection, hypothesis: str) -> dict[str, Any] | None:
        if not has_table(db, "hypothesis_grants"):
            return None
        row = db.execute("SELECT g.* FROM research_grants g JOIN hypothesis_grants h "
                         "ON h.grant_id=g.id WHERE h.hypothesis=?", (hypothesis,)).fetchone()
        return None if row is None else Campaigns._grant_terms(db, row)

    @staticmethod
    def _grant_terms(db: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        terms = dict(row)
        if has_table(db, "research_grant_amendments"):
            latest = db.execute("SELECT budget_ms, deadline FROM research_grant_amendments WHERE grant_id=? "
                                "ORDER BY rowid DESC LIMIT 1", (row["id"],)).fetchone()
            if latest is not None:
                terms.update(dict(latest))
        return terms

    def create(self, hypothesis: str, protocol: Protocol, *, evaluator: bytes, dataset: bytes,
               initial: bytes, key: bytes, budget_ms: int, deadline: int,
               sensitivity: Sensitivity = Sensitivity.PRIVATE, parent: str | None = None,
               reason: str = "initial campaign", grant: str | None = None,
               data_purpose: DataPurpose = DataPurpose.SEARCH, git_candidate: bool = False,
               metric: MetricContract | None = None, split_id: str | None = None) -> str:
        self.initialize()
        protocol = Protocol.parse(asdict(protocol))
        initial = validate_config(initial)
        from_json(dataset)
        parsed_metric = None if metric is None else MetricContract.parse(metric)
        if parsed_metric is not None and parsed_metric.direction != protocol.direction:
            raise RIError("metric contract direction must match the frozen protocol direction")
        limit = integer(budget_ms, protocol.timeout_seconds * 1000, 86_400_000)
        deadline = integer(deadline, 1, 2**53 - 1)
        authority = validate_key(key)
        sensitivity = Sensitivity(sensitivity)
        data_purpose = DataPurpose(data_purpose)
        reason = required(reason)
        spec = canonical(asdict(protocol))
        git_spec = None
        if git_candidate:
            from .git_candidate import manifest
            from .sandbox import provider_manifest

            source = manifest(initial)
            if source["base"] != source["commit"]:
                raise RIError("Git campaign initial candidate must equal the approved base commit")
            git_spec = (source["base"], source["path"], canonical(provider_manifest()))
        with self.ledger.transaction() as db:
            if db.execute("SELECT profile FROM settings").fetchone()[0] != "algorithm":
                raise RIError("local campaign execution requires the algorithm profile")
            qrow = db.execute("SELECT question FROM hypotheses WHERE id=?", (hypothesis,)).fetchone()
            if qrow is None:
                raise RIError("unknown research hypothesis")
            self._verify_question_authority(db, str(qrow["question"]), authority)
            if parent is not None:
                previous = self._get_campaign(db, parent)
                if previous["hypothesis"] != hypothesis:
                    raise RIError("revision must remain under the same hypothesis")
                self._authority(previous, key)
                if not db.execute("SELECT 1 FROM campaign_stops WHERE campaign=?", (parent,)).fetchone():
                    raise RIError("stop the prior campaign before revising its contract")
            self._attach_grant(db, hypothesis, authority, limit, deadline, grant)
            evaluator_id, data_id, initial_id = (self.ledger._put(db, content) for content in
                                                  (evaluator, dataset, initial))
            if split_id is not None:
                split_row = db.execute("SELECT * FROM frozen_splits WHERE id=?", (split_id,)).fetchone()
                if split_row is None:
                    raise RIError("unknown frozen split")
                if not hmac.compare_digest(split_row["authority"], authority):
                    raise RIError("incorrect research authority for frozen split")
                if split_row["dataset"] != data_id or tuple(from_json(split_row["seeds"])) != protocol.seeds:
                    raise RIError("campaign dataset or seeds do not match the frozen split")
            grant_row = self._grant(db, hypothesis)
            assert grant_row is not None
            self._bind_data_role(db, grant_row["id"], data_id, data_purpose, protocol.seeds)
            for asset in (evaluator_id, data_id, initial_id):
                self._classify(db, asset, list(Sensitivity).index(sensitivity))
            if data_purpose == DataPurpose.FINAL_HOLDOUT:
                self._classify(db, data_id, list(Sensitivity).index(Sensitivity.RESTRICTED))
            contract = evaluator_contract()
            execution_environment = environment_id()
            protocol_id = identity(["local-campaign-protocol-v1", spec, evaluator_id, data_id, contract])
            fields = (hypothesis, spec, protocol_id, evaluator_id, data_id, initial_id,
                      authority, limit, deadline, parent, reason, sensitivity, contract, execution_environment)
            campaign = identity(["campaign-v1", *fields])
            if db.execute("SELECT 1 FROM campaigns WHERE id=?", (campaign,)).fetchone():
                if self._data_purpose(db, campaign) != data_purpose:
                    raise RIError("campaign data purpose is frozen")
                existing = self._git_policy(db, campaign)
                if git_spec != (None if existing is None else tuple(existing)[1:]):
                    raise RIError("candidate policy is frozen")
                existing_metric = self._metric_contract(db, campaign)
                if parsed_metric is not None and existing_metric != parsed_metric.as_dict():
                    raise RIError("campaign metric contract is frozen")
                existing_split = self._campaign_split_id(db, campaign)
                if split_id is not None and existing_split != split_id:
                    raise RIError("campaign split identity is frozen")
                return campaign
            if deadline <= self.ledger.clock():
                raise RIError("campaign deadline must be in the future")
            db.execute("INSERT INTO campaigns VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (campaign, *fields))
            db.execute("INSERT INTO campaign_data_purposes VALUES (?, ?)", (campaign, data_purpose))
            if git_spec is not None:
                db.execute("INSERT INTO campaign_git_policies VALUES (?, ?, ?, ?)", (campaign, *git_spec))
            if parsed_metric is not None:
                db.execute("INSERT INTO campaign_metric_contracts VALUES (?, ?, ?, ?, ?)",
                           (campaign, parsed_metric.name, parsed_metric.unit,
                            parsed_metric.direction, parsed_metric.aggregation))
            if split_id is not None:
                db.execute("INSERT INTO campaign_splits VALUES (?, ?)", (campaign, split_id))
        return campaign

    def propose(self, campaign: str, candidate: bytes, rationale: str, *, expected: str,
                engineering: bytes | None = None, expected_revision: int | None = None,
                sensitivity: Sensitivity | None = None, operator_key: bytes | None = None) -> str:
        candidate = validate_config(candidate)
        with self.ledger.transaction() as db:
            return self._propose_in_tx(
                db, campaign, candidate, rationale, expected=expected, engineering=engineering,
                expected_revision=expected_revision, sensitivity=sensitivity, operator_key=operator_key,
            )

    def _propose_in_tx(self, db: sqlite3.Connection, campaign: str, candidate: bytes, rationale: str, *,
                       expected: str, engineering: bytes | None = None, expected_revision: int | None = None,
                       sensitivity: Sensitivity | None = None, operator_key: bytes | None = None) -> str:
        row = self._get_campaign(db, campaign)
        policy = self._git_policy(db, campaign)
        if policy is not None:
            from .git_candidate import manifest, verify_receipt_binding

            if operator_key is None or engineering is None:
                raise RIError("Git candidate requires operator EI approval")
            self._authority(row, operator_key)
            candidate_manifest = manifest(candidate)
            if (candidate_manifest["base"], candidate_manifest["path"]) != (policy["base"], policy["path"]):
                raise RIError("Git candidate is outside the frozen base or allowed path")
            verify_receipt_binding(engineering, candidate_manifest)
        baseline, sequence = self._incumbent(db, row)
        if expected_revision is None:
            reused = db.execute("SELECT 1 FROM campaign_promotions WHERE campaign=? AND before=?",
                                (campaign, expected)).fetchone()
            if reused is not None and expected == baseline:
                raise RIError("expected incumbent revision is required after a repeated digest")
            expected_revision = sequence
        expected_revision = integer(expected_revision, 0, 2**53 - 1)
        key = identity(["campaign-trial-v2", campaign, expected, expected_revision, digest(candidate)])
        declared = 0 if sensitivity is None else list(Sensitivity).index(Sensitivity(sensitivity))
        if db.execute("SELECT 1 FROM campaign_proposals WHERE id=?", (key,)).fetchone():
            self._classify(db, digest(candidate), declared)
            self._link_engineering(db, key, engineering, operator_key if policy is not None else None)
            return key
        self._open(db, row)
        if (expected, expected_revision) != (baseline, sequence):
            raise RIError("proposal baseline is no longer the incumbent")
        artifact = self.ledger._put(db, candidate)
        self._classify(db, artifact, max(declared, self._sensitivity(db, row, baseline, artifact)))
        if artifact == baseline or validate_config(self.ledger._read(db, baseline)) == candidate:
            raise RIError("candidate must differ from the incumbent configuration")
        db.execute("INSERT INTO campaign_proposals VALUES (?, ?, ?, ?, ?)",
                   (key, campaign, baseline, artifact, required(rationale)))
        db.execute("INSERT INTO proposal_revisions VALUES (?, ?)", (key, sequence))
        self._link_engineering(db, key, engineering, operator_key if policy is not None else None)
        return key

    def _link_engineering(self, db: sqlite3.Connection, trial: str, receipt: bytes | None,
                          key: bytes | None = None) -> None:
        if receipt is not None:
            artifact = self.ledger._put(db, receipt)
            db.execute("INSERT INTO campaign_engineering VALUES (?, ?) ON CONFLICT DO NOTHING", (trial, artifact))
            if key is not None:
                signature = hmac.digest(key, canonical(["git-ei-v1", trial, artifact]).encode(), "sha256").hex()
                db.execute("INSERT INTO git_candidate_approvals VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                           (trial, artifact, signature))

    def stop(self, campaign: str, key: bytes, reason: str) -> None:
        with self.ledger.transaction() as db:
            self._authority(self._get_campaign(db, campaign), key)
            db.execute("INSERT INTO campaign_stops VALUES (?, ?) ON CONFLICT(campaign) DO NOTHING",
                       (campaign, required(reason)))

    def current_configuration(self, campaign: str) -> tuple[str, dict[str, Any]]:
        with self.ledger.transaction(write=False) as db:
            row = self._get_campaign(db, campaign)
            incumbent, _ = self._incumbent(db, row)
            return incumbent, from_json(self.ledger._read(db, incumbent))

    def public_brief(self, campaign: str) -> dict[str, Any]:
        with self.ledger.transaction(write=False) as db:
            row = self._get_campaign(db, campaign)
            incumbent, sequence = self._incumbent(db, row)
            self._require_public(db, row, incumbent)
            config = from_json(self.ledger._read(db, incumbent))
            if self._git_policy(db, campaign) is not None:
                config = {field: config[field] for field in ("base", "commit", "tree", "path")}
            return {"campaign": campaign, "incumbent": incumbent,
                    "incumbent_revision": sequence,
                    "candidate_configuration": config,
                    "frozen_protocol": row["protocol_id"]}

    def inputs(self, trial: str) -> RunInputs:
        with self.ledger.transaction(write=False) as db:
            proposal = self._get_trial(db, trial)
            row = self._get_campaign(db, proposal["campaign"])
            hashes = {"evaluator": row["evaluator"], "dataset": row["dataset"],
                      "baseline": proposal["baseline"], "candidate": proposal["candidate"],
                      "protocol": row["protocol_id"]}
            assets = {name: self.ledger._read(db, value) for name, value in hashes.items()
                      if name != "protocol"}
            policy = self._git_policy(db, row["id"])
            return RunInputs(row["id"], Protocol.parse(from_json(row["protocol"])), hashes, assets,
                             None if policy is None else from_json(policy["provider"]))

    def authorize_final(self, trial: str, key: bytes, *, rationale: str = "initial final evaluation",
                        require_sealed_split: bool = False) -> str:
        """Freeze one operator-approved final or confirmatory evaluation."""
        self.initialize()
        rationale = required(rationale)
        with self.ledger.transaction() as db:
            proposal = self._get_trial(db, trial)
            campaign = self._get_campaign(db, proposal["campaign"])
            self._authority(campaign, key)
            self._open(db, campaign)
            if self._data_purpose(db, campaign["id"]) != DataPurpose.FINAL_HOLDOUT:
                raise RIError("final evaluation authorization requires a holdout trial")
            question = db.execute("SELECT question FROM hypotheses WHERE id=?",
                                  (campaign["hypothesis"],)).fetchone()[0]
            split_row = self._campaign_split(db, campaign["id"])
            sealed_split = split_row is not None and int(split_row["sealed"]) == 1
            if require_sealed_split and not sealed_split:
                raise RIError("sealed final holdout requires an operator-registered sealed split")
            manifest = self._split_manifest(db, campaign)
            split = identity(["final-evaluation-split-v1", from_json(manifest[0]), manifest[1]])
            policy = identity(["final-evaluation-policy-v1", campaign["protocol_id"],
                               proposal["baseline"], proposal["candidate"]])
            authorization = identity(["final-evaluation-v1", question, split, policy])
            existing_conf = db.execute("""SELECT id, trial FROM confirmatory_authorizations
                WHERE trial=?""", (trial,)).fetchone()
            if existing_conf is not None:
                if db.execute("SELECT 1 FROM final_authorization_revocations WHERE authorization=?",
                              (existing_conf["id"],)).fetchone():
                    raise RIError("final evaluation authorization was revoked for this trial")
                return str(existing_conf["id"])
            previous = db.execute("""SELECT a.trial, a.id,
                EXISTS(SELECT 1 FROM final_authorization_revocations r WHERE r.authorization=a.id) AS revoked
                FROM final_evaluation_authorizations a
                WHERE a.question=? OR a.split=?""", (question, split)).fetchall()
            if previous:
                if (len(previous) == 1 and (previous[0]["trial"], previous[0]["id"]) == (trial, authorization)
                        and not previous[0]["revoked"]):
                    return authorization
                same_split = db.execute("""SELECT 1 FROM final_evaluation_authorizations a
                    LEFT JOIN final_authorization_revocations r ON r.authorization=a.id
                    WHERE a.split=? AND r.authorization IS NULL""", (split,)).fetchone()
                if same_split is not None or not sealed_split:
                    raise RIError("final evaluation authorization already frozen for this question or split")
            if self._reserved_final_overlap(db, manifest):
                raise RIError("final evaluation authorization overlaps an already reserved split")
            prior_runs = db.execute("""SELECT c.*, h.question, COALESCE(d.purpose, 'SEARCH') AS purpose FROM campaigns c
                LEFT JOIN campaign_data_purposes d ON d.campaign=c.id JOIN hypotheses h ON h.id=c.hypothesis
                WHERE EXISTS (SELECT 1 FROM campaign_proposals p
                    JOIN campaign_runs r ON r.trial=p.id WHERE p.campaign=c.id)""").fetchall()
            if any(self._overlapping_split(manifest, self._split_manifest(db, row)) for row in prior_runs):
                raise RIError("final evaluation authorization cannot reopen a historical holdout")
            historical_same_q = any(row["question"] == question and row["purpose"] == DataPurpose.FINAL_HOLDOUT
                                    for row in prior_runs)
            if historical_same_q and not sealed_split:
                raise RIError("final evaluation authorization cannot reopen a historical holdout")
            if not previous:
                db.execute("INSERT INTO final_evaluation_authorizations VALUES (?, ?, ?, ?, ?)",
                           (question, split, trial, policy, authorization))
                if split_row is not None:
                    db.execute("INSERT INTO confirmatory_authorizations VALUES (?, ?, ?, ?, ?, ?, ?)",
                               (authorization, question, split_row["id"], trial, policy, 1, rationale))
                return authorization
            assert split_row is not None
            if db.execute("SELECT 1 FROM confirmatory_authorizations WHERE split_id=?",
                          (split_row["id"],)).fetchone():
                raise RIError("final evaluation authorization already frozen for this question or split")
            prior_versions = int(db.execute("""SELECT COUNT(*) FROM confirmatory_authorizations
                WHERE question=?""", (question,)).fetchone()[0])
            study_version = max(2, prior_versions + 1)
            conf_id = identity(["confirmatory-evaluation-v1", question, split_row["id"], policy, study_version])
            db.execute("INSERT INTO confirmatory_authorizations VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (conf_id, question, split_row["id"], trial, policy, study_version, rationale))
            return conf_id

    def revoke_final_authorization(self, authorization: str, key: bytes, reason: str) -> dict[str, Any]:
        """Revoke an unused final evaluation authorization; consumed authorizations stay permanently spent."""
        self.initialize()
        reason = required(reason)
        with self.ledger.transaction() as db:
            legacy = db.execute("SELECT trial FROM final_evaluation_authorizations WHERE id=?",
                                (authorization,)).fetchone()
            conf = db.execute("SELECT trial FROM confirmatory_authorizations WHERE id=?",
                              (authorization,)).fetchone()
            target = conf or legacy
            if target is None:
                raise RIError("unknown final evaluation authorization")
            proposal = self._get_trial(db, target["trial"])
            campaign = self._get_campaign(db, proposal["campaign"])
            self._authority(campaign, key)
            if (db.execute("SELECT 1 FROM final_evaluation_access WHERE authorization=?", (authorization,)).fetchone()
                    or db.execute("SELECT 1 FROM confirmatory_access WHERE authorization=?",
                                  (authorization,)).fetchone()):
                raise RIError("consumed final evaluation authorization cannot be revoked")
            existing = db.execute("SELECT * FROM final_authorization_revocations WHERE authorization=?",
                                  (authorization,)).fetchone()
            if existing is not None:
                if existing["reason"] == reason:
                    return dict(existing)
                raise RIError("final evaluation authorization is already revoked")
            now = self.ledger.clock()
            db.execute("INSERT INTO final_authorization_revocations VALUES (?, ?, ?)", (authorization, reason, now))
            return {"authorization": authorization, "reason": reason, "revoked_at": now}

    def _campaign_split_id(self, db: sqlite3.Connection, campaign: str) -> str | None:
        if not has_table(db, "campaign_splits"):
            return None
        row = db.execute("SELECT split_id FROM campaign_splits WHERE campaign=?", (campaign,)).fetchone()
        return None if row is None else str(row["split_id"])

    def _campaign_split(self, db: sqlite3.Connection, campaign: str) -> sqlite3.Row | None:
        split_id = self._campaign_split_id(db, campaign)
        if split_id is None or not has_table(db, "frozen_splits"):
            return None
        return cast(sqlite3.Row | None, db.execute("SELECT * FROM frozen_splits WHERE id=?", (split_id,)).fetchone())

    @staticmethod
    def _metric_contract(db: sqlite3.Connection, campaign: str) -> dict[str, str] | None:
        if not has_table(db, "campaign_metric_contracts"):
            return None
        row = db.execute("SELECT name, unit, direction, aggregation FROM campaign_metric_contracts WHERE campaign=?",
                         (campaign,)).fetchone()
        return None if row is None else dict(row)

    def _split_manifest(self, db: sqlite3.Connection, campaign: sqlite3.Row
                        ) -> tuple[str, tuple[int, ...], str, str | None, tuple[str, ...] | None, str | None]:
        protocol = Protocol.parse(from_json(campaign["protocol"]))
        split_row = self._campaign_split(db, campaign["id"])
        family = None if split_row is None else str(split_row["family"])
        sample_ids = (None if split_row is None or split_row["sample_ids"] is None
                      else tuple(str(item) for item in from_json(split_row["sample_ids"])))
        generator = None if split_row is None or split_row["generator"] is None else str(split_row["generator"])
        return (canonical(from_json(self.ledger._read(db, campaign["dataset"]))),
                protocol.seeds, str(campaign["evaluator"]), family, sample_ids, generator)

    @staticmethod
    def _overlapping_split(
        first: tuple[str, tuple[int, ...], str, str | None, tuple[str, ...] | None, str | None],
        second: tuple[str, tuple[int, ...], str, str | None, tuple[str, ...] | None, str | None],
    ) -> bool:
        if first[4] is not None and second[4] is not None and not set(first[4]).isdisjoint(second[4]):
            return True
        seeds_overlap = not set(first[1]).isdisjoint(second[1])
        if not seeds_overlap:
            return False
        if first[5] is not None and second[5] is not None and first[5] == second[5]:
            return True
        if first[3] is not None and second[3] is not None and first[3] == second[3]:
            return True
        if first[0] == second[0]:
            return True
        # Conservative evaluator+seed guard unless BOTH sides prove distinct generators, families, and disjoint samples.
        distinct_proven_generators = (
            first[5] is not None and second[5] is not None and first[5] != second[5]
            and first[3] is not None and second[3] is not None and first[3] != second[3]
            and first[4] is not None and second[4] is not None
        )
        if first[2] == second[2] and not distinct_proven_generators:
            return True
        return False

    def _reserved_final_overlap(
        self, db: sqlite3.Connection,
        manifest: tuple[str, tuple[int, ...], str, str | None, tuple[str, ...] | None, str | None],
        except_auth: str | None = None,
        except_order: int | None = None,
    ) -> bool:
        revoked_join = ("LEFT JOIN final_authorization_revocations rev ON rev.authorization=a.id"
                        if has_table(db, "final_authorization_revocations") else "")
        revoked_where = "AND rev.authorization IS NULL" if revoked_join else ""
        reservations = list(db.execute(f"""SELECT c.* FROM final_evaluation_authorizations a
            LEFT JOIN final_evaluation_access used ON used.authorization=a.id
            {revoked_join}
            JOIN campaign_proposals p ON p.id=a.trial JOIN campaigns c ON c.id=p.campaign
            WHERE (:own IS NULL OR (a.rowid<>:own AND (a.rowid<:own OR used.run IS NOT NULL)))
              AND (:auth IS NULL OR a.id<>:auth)
              {revoked_where}""", {"own": except_order, "auth": except_auth}))
        if has_table(db, "confirmatory_authorizations"):
            reservations.extend(db.execute(f"""SELECT c.* FROM confirmatory_authorizations a
                LEFT JOIN confirmatory_access used ON used.authorization=a.id
                {revoked_join}
                JOIN campaign_proposals p ON p.id=a.trial JOIN campaigns c ON c.id=p.campaign
                WHERE (:auth IS NULL OR a.id<>:auth)
                  {revoked_where}""", {"auth": except_auth}))
        return any(self._overlapping_split(manifest, self._split_manifest(db, row)) for row in reservations)

    def acquire(self, trial: str, worker: str, execution: dict[str, str], key: bytes,
                *, reproduce: str | None = None, expected_search_generation: int | None = None) -> RunLease:
        self.initialize()
        with self.ledger.transaction() as db:
            proposal = self._get_trial(db, trial)
            row = self._get_campaign(db, proposal["campaign"])
            self._authority(row, key)
            if reproduce is None and has_table(db, "discovery_records") and db.execute("""SELECT 1
                FROM discovery_records b JOIN discovery_records r ON r.question=b.question
                AND json_extract(r.payload,'$.plan')=json_extract(b.payload,'$.plan')
                WHERE b.kind='trial_binding' AND r.kind='plan_retirement' AND json_extract(b.payload,'$.trial')=?""",
                    (trial,)).fetchone():
                raise RIError("research plan for this trial is retired")
            self._verify_engineering(db, row, proposal, key, execution)
            if execution.get("contract") != row["execution_contract"]:
                raise RIError("runner implementation differs from the frozen evaluation contract")
            if reproduce is None and execution.get("environment") != row["search_environment"]:
                raise RIError("search environment differs from the frozen campaign")
            now = self._open(db, row)
            self._reap(db, row["id"], now)
            runs = db.execute("""SELECT r.*, s.disposition FROM campaign_runs r
                LEFT JOIN campaign_settlements s ON s.run=r.id WHERE r.trial=? ORDER BY generation""",
                              (trial,)).fetchall()
            searches = [run for run in runs if run["mode"] == "search"]
            if expected_search_generation is not None:
                latest = searches[-1]["generation"] if searches else 0
                if latest != expected_search_generation:
                    raise SearchRunChanged("trial has a newer search run; refresh its research plan")
            spec = Protocol.parse(from_json(row["protocol"]))
            reserve = spec.timeout_seconds * 1000
            if now + spec.timeout_seconds > row["deadline"]:
                raise RIError("the frozen attempt window would exceed the campaign deadline")
            reserved, charged = self._budget(db, row["id"])
            if reserve > row["budget_ms"] - reserved - charged:
                raise RIError("campaign budget exhausted")
            grant = self._grant(db, row["hypothesis"])
            if grant is None:
                raise RIError("historical campaign has no research grant; open a managed revision")
            if not hmac.compare_digest(grant["authority"], validate_key(key)):
                raise RIError("incorrect research authority")
            if now + spec.timeout_seconds > grant["deadline"]:
                raise RIError("research grant deadline would be exceeded")
            grant_reserved, grant_charged = self._grant_budget(db, grant["id"], now)
            if reserve > grant["budget_ms"] - grant_reserved - grant_charged:
                raise RIError("research grant budget exhausted")
            authorization = None
            confirmatory = None
            if self._data_purpose(db, row["id"]) == DataPurpose.FINAL_HOLDOUT:
                authorization = db.execute("""SELECT a.id, a.rowid AS ordinal FROM final_evaluation_authorizations a
                    LEFT JOIN final_evaluation_access used ON used.authorization=a.id
                    LEFT JOIN final_authorization_revocations rev ON rev.authorization=a.id
                    WHERE a.trial=? AND used.run IS NULL AND rev.authorization IS NULL""", (trial,)).fetchone()
                if has_table(db, "confirmatory_authorizations"):
                    confirmatory = db.execute("""SELECT a.id FROM confirmatory_authorizations a
                        LEFT JOIN confirmatory_access used ON used.authorization=a.id
                        LEFT JOIN final_authorization_revocations rev ON rev.authorization=a.id
                        WHERE a.trial=? AND used.run IS NULL AND rev.authorization IS NULL""", (trial,)).fetchone()
                active_auth = authorization["id"] if authorization is not None else (
                    confirmatory["id"] if confirmatory is not None else None)
                if active_auth is None or reproduce is not None:
                    raise RIError("final evaluation authorization is missing or already consumed")
                ordinal = authorization["ordinal"] if authorization is not None else None
                if self._reserved_final_overlap(db, self._split_manifest(db, row),
                                                except_auth=active_auth, except_order=ordinal):
                    raise RIError("final evaluation authorization overlaps an earlier reserved or spent split")
            elif self._reserved_final_overlap(db, self._split_manifest(db, row)):
                raise RIError("final evaluation authorization forbids access through a different purpose")
            mode = "search" if reproduce is None else "reproduction"
            if reproduce is not None and not any(
                r["id"] == reproduce and r["disposition"] in ("PROMOTED", "RECORDED", "STALE_INCUMBENT")
                for r in runs if r["mode"] == "search"
            ):
                raise RIError("reproduction requires a settled, valid search run from this trial")
            if any(run["disposition"] is None for run in runs):
                raise RIError("trial already has a live attempt")
            if reproduce is None:
                if not self._matches_incumbent(db, row, proposal):
                    raise RIError("proposal baseline is no longer the incumbent")
                if (len(searches) >= min(spec.attempts, spec.budget_seconds // spec.timeout_seconds)
                        or any(run["disposition"] not in ("EXPIRED", "RETRYABLE") for run in searches)):
                    raise RIError("search trial is terminal or out of attempt budget")
            token = secrets.token_hex(32)
            generation = len(runs) + 1
            run_id = run_identity(trial, generation, execution, token)
            db.execute("INSERT INTO campaign_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (run_id, trial, generation, mode, reproduce, required(worker), token,
                        canonical(execution), now + spec.timeout_seconds + 5, reserve))
            if authorization is not None:
                db.execute("INSERT INTO final_evaluation_access VALUES (?, ?)", (authorization[0], run_id))
            if confirmatory is not None:
                db.execute("INSERT INTO confirmatory_access VALUES (?, ?)", (confirmatory[0], run_id))
            return RunLease(run_id, trial, generation, token)

    def settle(self, lease: RunLease, receipt: bytes, key: bytes) -> dict[str, Any]:
        self.initialize()
        with self.ledger.transaction() as db:
            proposal = self._get_trial(db, lease.trial)
            row = self._get_campaign(db, proposal["campaign"])
            run = db.execute("SELECT * FROM campaign_runs WHERE id=? AND trial=? AND generation=?",
                             (lease.run, lease.trial, lease.generation)).fetchone()
            if run is None or not hmac.compare_digest(lease.token, run["token"]):
                raise RIError("unknown or fenced run lease")
            claim = open_receipt(receipt, key, row["authority"])
            self._verify_engineering(db, row, proposal, key, from_json(run["execution"]))
            expected = {"campaign": row["id"], "trial": lease.trial, "run": lease.run,
                        "generation": lease.generation, "execution": from_json(run["execution"]),
                        "inputs": {"evaluator": row["evaluator"], "dataset": row["dataset"],
                                   "baseline": proposal["baseline"], "candidate": proposal["candidate"],
                                   "protocol": row["protocol_id"]}}
            if (type(claim["generation"]) is not int or any(claim[field] != value
                                                             for field, value in expected.items())):
                raise RIError("receipt does not bind this campaign, trial, run, generation and inputs")
            elapsed = integer(claim["elapsed_ms"], 1, 86_400_000)
            protocol = Protocol.parse(from_json(row["protocol"]))
            decision = verified_decision(protocol, claim["observation"])
            existing = db.execute("SELECT * FROM campaign_settlements WHERE run=?", (lease.run,)).fetchone()
            if existing is not None:
                if existing["disposition"] == "EXPIRED" and self.ledger.clock() >= run["expires"]:
                    return self._late(db, row, proposal, run, receipt, elapsed, claim["observation"])
                if self.ledger._read(db, existing["receipt"]) != receipt:
                    raise RIError("settled run evidence cannot be replaced")
                return dict(existing)
            if self.ledger.clock() >= run["expires"]:
                self._reap(db, row["id"], self.ledger.clock())
                return self._late(db, row, proposal, run, receipt, elapsed, claim["observation"])
            disposition = self._disposition(db, row, proposal, run, decision, elapsed, claim["observation"], key)
            charges = max(1, elapsed)
            artifact = self.ledger._put(db, receipt)
            self._link_receipt(db, row, proposal, artifact, claim["observation"])
            settled = (lease.run, charges, artifact, decision, disposition)
            db.execute("INSERT INTO campaign_settlements VALUES (?, ?, ?, ?, ?)", settled)
            settled_at = self.ledger.clock()
            db.execute("INSERT INTO campaign_run_times VALUES (?, ?, ?)",
                       (lease.run, settled_at, settled_at if disposition == "PROMOTED" else None))
            return {"run": lease.run, "charged_ms": charges, "receipt": artifact,
                    "decision": decision, "disposition": disposition}

    def _late(self, db: sqlite3.Connection, campaign: sqlite3.Row, proposal: sqlite3.Row,
              run: sqlite3.Row, receipt: bytes, elapsed: int, observation: dict[str, Any]) -> dict[str, Any]:
        earlier = db.execute("SELECT receipt FROM campaign_late_receipts WHERE run=?", (run["id"],)).fetchone()
        if earlier is not None and self.ledger._read(db, earlier["receipt"]) != receipt:
            raise RIError("settled run evidence cannot be replaced")
        artifact = self.ledger._put(db, receipt)
        self._link_receipt(db, campaign, proposal, artifact, observation)
        db.execute("INSERT INTO campaign_late_receipts VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                   (run["id"], artifact, elapsed))
        return {"run": run["id"], "charged_ms": max(run["reserved_ms"], elapsed), "receipt": artifact,
                "decision": Decision.BLOCKED, "disposition": "LATE_EVIDENCE_ONLY"}

    def store_candidate_response(self, lease: RunLease, key: bytes, response: bytes) -> str:
        if len(response) > 8192:
            raise RIError("candidate response exceeds capture limit")
        with self.ledger.transaction() as db:
            trial = self._get_trial(db, lease.trial)
            campaign = self._get_campaign(db, trial["campaign"])
            self._authority(campaign, key)
            if not db.execute("SELECT 1 FROM campaign_runs WHERE id=? AND trial=? AND generation=? AND token=?",
                              (lease.run, lease.trial, lease.generation, lease.token)).fetchone():
                raise RIError("unknown or fenced run lease")
            artifact = self.ledger._put(db, response)
            self._derive(db, campaign, trial, artifact)
            return artifact

    def candidate_response(self, trial: str, run: str, key: bytes, seed: int, arm: str) -> bytes:
        evidence = self.evidence(trial, run, key)
        with self.ledger.transaction(write=False) as db:
            campaign = self._get_campaign(db, self._get_trial(db, trial)["campaign"])
            claim = open_receipt(self.ledger._read(db, evidence["receipt"]), key, campaign["authority"])
            runs = claim["observation"]["arms"].get(arm, {}).get("runs", [])
            for sample in runs:
                if sample["seed"] == seed and sample.get("candidate_response_artifact"):
                    return self.ledger._read(db, sample["candidate_response_artifact"])
        raise RIError("no preserved candidate response for this run, seed and arm")

    def _link_receipt(self, db: sqlite3.Connection, campaign: sqlite3.Row, proposal: sqlite3.Row,
                      artifact: str, observation: dict[str, Any]) -> None:
        responses = []
        for arm in observation["arms"].values():
            for sample in arm["runs"]:
                response = sample.get("candidate_response_artifact")
                if response is not None:
                    content = self.ledger._read(db, response)
                    if sample["outcome"] == "ok" and identity(from_json(content)) != sample.get(
                        "candidate_response_sha256"
                    ):
                        raise RIError("preserved candidate response does not match the checked response")
                    responses.append(response)
        self._derive(db, campaign, proposal, artifact, *responses)

    def _derive(self, db: sqlite3.Connection, campaign: sqlite3.Row, proposal: sqlite3.Row,
                artifact: str, *additional: str) -> None:
        self._classify(db, artifact, list(Sensitivity).index(Sensitivity(campaign["sensitivity"])))
        self._link_assets(db, artifact, campaign["dataset"], campaign["evaluator"], proposal["baseline"],
                          proposal["candidate"], *additional)

    @staticmethod
    def _link_assets(db: sqlite3.Connection, artifact: str, *sources: str) -> None:
        for source in set(sources) - {artifact}:
            db.execute("INSERT INTO artifact_dependencies VALUES (?, ?) ON CONFLICT DO NOTHING", (artifact, source))

    def _disposition(self, db: sqlite3.Connection, row: sqlite3.Row, proposal: sqlite3.Row,
                     run: sqlite3.Row, decision: Decision, elapsed: int, observation: dict[str, Any],
                     key: bytes) -> str:
        if elapsed > run["reserved_ms"]:
            return "BUDGET_OVERRUN"
        if decision == Decision.INVALID:
            return "RETRYABLE" if observation["outcome"] == "timeout" else "INVALID"
        if run["mode"] == "reproduction":
            original = db.execute("SELECT decision, receipt FROM campaign_settlements WHERE run=?",
                                  (run["original"],)).fetchone()
            prior = open_receipt(self.ledger._read(db, original["receipt"]), key, row["authority"])
            matched = decision == original["decision"] and prior["observation"]["scores"] == observation["scores"]
            return "REPRODUCED" if matched else "DIVERGENT"
        now = self.ledger.clock()
        grant = self._grant(db, row["hypothesis"])
        if self._closed(db, row, now) or (grant is not None and now >= grant["deadline"]):
            return "CAMPAIGN_CLOSED"
        if not self._matches_incumbent(db, row, proposal):
            return "STALE_INCUMBENT"
        if decision != Decision.PROMOTE:
            return "RECORDED"
        if self._data_purpose(db, row["id"]) != DataPurpose.SEARCH:
            return "EVALUATED_ONLY"
        incumbent, sequence = self._incumbent(db, row)
        db.execute("INSERT INTO campaign_promotions VALUES (?, ?, ?, ?, ?)",
                   (row["id"], sequence + 1, run["id"], incumbent, proposal["candidate"]))
        return "PROMOTED"

    def status(self, campaign: str) -> dict[str, Any]:
        with self.ledger.transaction(write=False) as db:
            row = self._get_campaign(db, campaign)
            now = self.ledger.clock()
            incumbent, sequence = self._incumbent(db, row)
            reserved, charged = self._budget(db, campaign, now)
            remaining = max(0, row["budget_ms"] - charged - reserved)
            grant = self._grant(db, row["hypothesis"])
            grant_summary = None
            if grant is not None:
                grant_reserved, grant_charged = self._grant_budget(db, grant["id"], now)
                grant_remaining = max(0, grant["budget_ms"] - grant_reserved - grant_charged)
                remaining = min(remaining, grant_remaining)
                grant_summary = {"id": grant["id"], "deadline": grant["deadline"], "budget_ms": grant["budget_ms"],
                                 "reserved_ms": grant_reserved, "charged_ms": grant_charged,
                                 "remaining_ms": grant_remaining}
            state = ("CLOSED" if self._closed(db, row, now) or (grant is not None and now >= grant["deadline"]) else
                     "BUDGET_EXHAUSTED" if remaining < 1000 * from_json(row["protocol"])["timeout_seconds"]
                     else "OPEN")
            history = [dict(item) for item in db.execute("""SELECT p.id AS trial, p.baseline, p.candidate,
                p.rationale, r.id AS run, r.generation, r.worker, r.mode, r.original, s.decision,
                CASE WHEN s.disposition IS NULL AND r.expires <= ? THEN 'EXPIRED'
                     WHEN s.disposition IS NULL AND r.id IS NOT NULL THEN 'RUNNING'
                     WHEN s.disposition IS NULL THEN 'PENDING' ELSE s.disposition END AS disposition,
                COALESCE(MAX(s.charged_ms, COALESCE(l.observed_ms, 0)),
                         CASE WHEN r.expires <= ? THEN r.reserved_ms END) AS charged_ms,
                s.receipt, l.receipt AS late_receipt FROM campaign_proposals p LEFT JOIN campaign_runs r ON r.trial=p.id
                LEFT JOIN campaign_settlements s ON s.run=r.id LEFT JOIN campaign_late_receipts l ON l.run=r.id
                WHERE p.campaign=?
                ORDER BY p.rowid, r.generation""", (now, now, campaign))]
            engineering = [dict(item) for item in db.execute("""SELECT e.trial, e.receipt
                FROM campaign_engineering e JOIN campaign_proposals p ON p.id=e.trial
                WHERE p.campaign=? ORDER BY e.trial, e.receipt""", (campaign,))]
            return {"campaign": campaign, "frozen_protocol": row["protocol_id"], "state": state,
                    "incumbent": incumbent, "sequence": sequence, "sensitivity": row["sensitivity"],
                    "decision_layer": "TRIAL_RULE_ONLY", "search_environment": row["search_environment"],
                    "reproduction_policy": "EXACT_PAIRED_SCORES_AND_DECISION",
                    "data_purpose": self._data_purpose(db, campaign),
                    "metric_contract": self._metric_contract(db, campaign),
                    "split_id": self._campaign_split_id(db, campaign),
                    "budget_ms": row["budget_ms"], "reserved_ms": reserved, "charged_ms": charged,
                    "remaining_ms": remaining, "history": history, "engineering": engineering,
                    "budget_policy": "SOFT_WALL_TIME",
                    "timing_model": "SOFT_WALL_TIME_SAMPLE_BOUNDED",
                    "grant": grant_summary}

    def evidence(self, trial: str, run: str, key: bytes) -> dict[str, Any]:
        inputs = self.inputs(trial)
        with self.ledger.transaction(write=False) as db:
            row = self._get_campaign(db, inputs.campaign)
            self._authority(row, key)
            result = db.execute("""SELECT s.*, l.receipt AS late_receipt FROM campaign_settlements s
                JOIN campaign_runs r ON s.run=r.id LEFT JOIN campaign_late_receipts l ON l.run=r.id
                WHERE r.trial=? AND r.id=?""", (trial, run)).fetchone()
            artifact = None if result is None else result["receipt"] or result["late_receipt"]
            if artifact is None:
                raise RIError("no authenticated receipt for this run")
            claim = open_receipt(self.ledger._read(db, artifact), key, row["authority"])
            if (claim["trial"] != trial or claim["run"] != run or claim["campaign"] != inputs.campaign
                    or claim["inputs"] != inputs.hashes
                    or (verified_decision(inputs.protocol, claim["observation"]) != result["decision"]
                        and result["late_receipt"] is None)):
                raise RIError("receipt no longer matches the recorded experiment")
            times = (db.execute("SELECT settled_at, promotion_recorded_at FROM campaign_run_times WHERE run=?",
                                (run,)).fetchone() if has_table(db, "campaign_run_times") else None)
            timing: dict[str, Any] = {**(claim.get("timing") or {}), **(dict(times) if times is not None else {})}
            timing.setdefault("measured_samples_ms", claim["elapsed_ms"])
            if (isinstance(timing.get("started_at"), (int, float))
                    and isinstance(timing.get("settled_at"), (int, float))
                    and timing["settled_at"] >= timing["started_at"]):
                timing["settled_wall_ms"] = round((timing["settled_at"] - timing["started_at"]) * 1000, 3)
            timing["timing_model"] = "SOFT_WALL_TIME_SAMPLE_BOUNDED"
            # Raw evaluator stdout/stderr can contain restricted information.
            return {"receipt": artifact, "trial": trial, "run": run,
                    "execution": claim["execution"], "elapsed_ms": claim["elapsed_ms"],
                    "provenance": "AUTHENTICATED_EXECUTION",
                    "metric_contract": self._metric_contract(db, inputs.campaign),
                    "split_id": self._campaign_split_id(db, inputs.campaign),
                    "timing": timing,
                    "reproduction": "MATCHED_PRIOR_RUN" if result["disposition"] == "REPRODUCED" else None,
                    "decision": result["decision"],
                    "disposition": "LATE_EVIDENCE_ONLY" if result["late_receipt"] else result["disposition"]}

    def _open(self, db: sqlite3.Connection, row: sqlite3.Row) -> float:
        now = self.ledger.clock()
        if self._closed(db, row, now):
            raise RIError("campaign stopped or deadline reached")
        return now

    def research_feedback(self, trial: str, run: str, key: bytes, *, public: bool = False) -> dict[str, Any]:
        import statistics

        evidence = self.evidence(trial, run, key)
        with self.ledger.transaction(write=False) as db:
            proposal = self._get_trial(db, trial)
            campaign = self._get_campaign(db, proposal["campaign"])
            if public:
                self._require_public(db, campaign, proposal["baseline"], proposal["candidate"], evidence["receipt"])
            purpose = self._data_purpose(db, campaign["id"])
            claim = open_receipt(self.ledger._read(db, evidence["receipt"]), key, campaign["authority"])
            spec = Protocol.parse(from_json(campaign["protocol"]))
            observation = claim["observation"]
            direction = 1 if spec.direction == "max" else -1
            effects = ([direction * (after - before) for _, before, after in observation["scores"]]
                       if observation["outcome"] == "ok" else [])
            before, after = [from_json(self.ledger._read(db, proposal[field])) for field in ("baseline", "candidate")]
            changed = sorted(name for name in before.keys() | after.keys()
                             if name not in before or name not in after or before[name] != after[name])
            candidate_diff: dict[str, object] = {"changed_fields": changed}
            if self._git_policy(db, campaign["id"]) is not None:
                import difflib

                operations = list(difflib.ndiff(before["source"].splitlines(), after["source"].splitlines()))
                candidate_diff = {"path": after["path"], "before_commit": before["commit"],
                                  "after_commit": after["commit"], "added": sum(s.startswith("+ ") for s in operations),
                                  "removed": sum(s.startswith("- ") for s in operations)}
            summary = ({"n": len(effects), "min": min(effects), "mean": statistics.fmean(effects),
                        "median": statistics.median(effects),
                        "max": max(effects), "gap_to_promotion": max(0, spec.promote_delta - min(effects))}
                       if effects else None)
            return {"trial": trial, "run": run, "purpose": purpose, "changed_fields": changed,
                    "candidate_diff": candidate_diff,
                    "metric_contract": self._metric_contract(db, campaign["id"]),
                    "split_id": self._campaign_split_id(db, campaign["id"]),
                    "signed_effect": summary, "outcome": observation["outcome"],
                    "disposition": evidence["disposition"], "elapsed_ms": evidence["elapsed_ms"],
                    "timing_model": "SOFT_WALL_TIME_SAMPLE_BOUNDED",
                    "open_question": "Does the observed effect generalize across independent validation systems?"}

    def publish_public_feedback(self, trial: str, run: str, key: bytes) -> str:
        """Operator publishes a sanitized public feedback summary for least-privilege Agent reads."""
        self.initialize()
        summary = self.research_feedback(trial, run, key, public=True)
        evidence = self.evidence(trial, run, key)
        with self.ledger.transaction() as db:
            proposal = self._get_trial(db, trial)
            campaign = self._get_campaign(db, proposal["campaign"])
            self._require_public(db, campaign, proposal["baseline"], proposal["candidate"], evidence["receipt"])
            artifact = self.ledger._put(db, canonical(summary).encode())
            self._derive(db, campaign, proposal, artifact, evidence["receipt"])
            db.execute("INSERT INTO campaign_public_feedback VALUES (?, ?, ?, ?) ON CONFLICT(run) DO NOTHING",
                       (run, campaign["id"], trial, artifact))
            return artifact

    def public_feedback(self, run: str) -> dict[str, Any]:
        """Read an operator-published public feedback summary without requiring an operator key."""
        with self.ledger.transaction(write=False) as db:
            if not has_table(db, "campaign_public_feedback"):
                raise RIError("no public feedback published for this run")
            row = db.execute("SELECT * FROM campaign_public_feedback WHERE run=?", (run,)).fetchone()
            if row is None:
                raise RIError("no public feedback published for this run")
            campaign = self._get_campaign(db, row["campaign"])
            proposal = self._get_trial(db, row["trial"])
            self._require_public(db, campaign, proposal["baseline"], proposal["candidate"], row["artifact"])
            return cast(dict[str, Any], from_json(self.ledger._read(db, row["artifact"])))

    def submit_agent_plan(self, question: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Atomically enqueue a least-privilege Agent plan proposal into agent_inbox."""
        self.initialize()
        if payload.get("fidelity") not in {"theory", "counterexample", "pilot", "validation"}:
            raise RIError("least-privilege Agent can only propose non-holdout plans")
        exp_info = float(payload["expected_information"])
        res_val = float(payload["research_value"])
        if not 0 < exp_info <= 1 or not 0 < res_val <= 1:
            raise RIError("normalized research value and expected information must be in (0, 1]")
        cleaned = {
            "hypothesis": required(str(payload["hypothesis"])),
            "task": required(str(payload["task"])),
            "discriminator": required(str(payload["discriminator"])),
            "fidelity": str(payload["fidelity"]),
            "expected_information": exp_info,
            "research_value": res_val,
            "cost_ms": integer(payload["cost_ms"], 1, 86_400_000),
            "validation": payload.get("validation"),
        }
        with self.ledger.transaction() as db:
            if not self._is_question_public(db, question):
                raise RIError("question is not approved for least-privilege Agent access")
            if not db.execute("SELECT 1 FROM hypotheses WHERE id=? AND question=?",
                              (cleaned["hypothesis"], question)).fetchone():
                raise RIError("hypothesis does not belong to this question")
            prop_id = identity(["agent-inbox-v1", "plan_proposal", question, cleaned])
            if db.execute("SELECT 1 FROM agent_inbox WHERE id=?", (prop_id,)).fetchone():
                dec = db.execute("SELECT decision, accepted_id FROM agent_inbox_decisions WHERE proposal_id=?",
                                 (prop_id,)).fetchone()
                state = "PENDING_OPERATOR_APPROVAL" if dec is None else str(dec["decision"])
                return {"id": prop_id, "state": state,
                        "accepted_id": None if dec is None else dec["accepted_id"], "deduplicated": True}
            pending = int(db.execute("""SELECT COUNT(*) FROM agent_inbox i
                LEFT JOIN agent_inbox_decisions d ON d.proposal_id=i.id
                WHERE i.target=? AND i.kind='plan_proposal' AND d.proposal_id IS NULL""",
                                     (question,)).fetchone()[0])
            if pending >= MAX_PENDING_INBOX:
                raise RIError("agent plan proposal inbox limit reached")
            db.execute("INSERT INTO agent_inbox VALUES (?, ?, ?, ?, ?)",
                       (prop_id, "plan_proposal", question, canonical(cleaned), self.ledger.clock()))
            return {"id": prop_id, "state": "PENDING_OPERATOR_APPROVAL", "deduplicated": False}

    def submit_agent_candidate(self, campaign: str, candidate: bytes, rationale: str, *,
                               expected: str, expected_revision: int | None = None) -> dict[str, Any]:
        """Atomically verify PUBLIC status and enqueue an Agent candidate into agent_inbox (no TOCTOU)."""
        self.initialize()
        normalized = validate_config(candidate)
        rationale = required(rationale)
        with self.ledger.transaction() as db:
            row = self._get_campaign(db, campaign)
            self._open(db, row)
            incumbent, sequence = self._incumbent(db, row)
            self._require_public(db, row, incumbent)
            rev = sequence if expected_revision is None else integer(expected_revision, 0, 2**53 - 1)
            if (expected, rev) != (incumbent, sequence):
                raise RIError("proposal baseline is no longer the incumbent")
            if digest(normalized) == incumbent or validate_config(self.ledger._read(db, incumbent)) == normalized:
                raise RIError("candidate must differ from the incumbent configuration")
            payload = {
                "candidate": from_json(normalized), "candidate_sha256": digest(normalized),
                "rationale": rationale, "expected": expected, "expected_revision": rev,
            }
            prop_id = identity(["agent-inbox-v1", "candidate_proposal", campaign, payload])
            if db.execute("SELECT 1 FROM agent_inbox WHERE id=?", (prop_id,)).fetchone():
                dec = db.execute("SELECT decision, accepted_id FROM agent_inbox_decisions WHERE proposal_id=?",
                                 (prop_id,)).fetchone()
                state = "PENDING_OPERATOR_APPROVAL" if dec is None else str(dec["decision"])
                return {"id": prop_id, "state": state,
                        "accepted_id": None if dec is None else dec["accepted_id"], "deduplicated": True}
            pending = int(db.execute("""SELECT COUNT(*) FROM agent_inbox i
                LEFT JOIN agent_inbox_decisions d ON d.proposal_id=i.id
                WHERE i.target=? AND i.kind='candidate_proposal' AND d.proposal_id IS NULL""",
                                     (campaign,)).fetchone()[0])
            if pending >= MAX_PENDING_INBOX:
                raise RIError("agent candidate proposal inbox limit reached")
            db.execute("INSERT INTO agent_inbox VALUES (?, ?, ?, ?, ?)",
                       (prop_id, "candidate_proposal", campaign, canonical(payload), self.ledger.clock()))
            return {"id": prop_id, "state": "PENDING_OPERATOR_APPROVAL", "deduplicated": False}

    def list_agent_inbox(self, target: str | None = None, *, public_only: bool = False) -> list[dict[str, Any]]:
        """List Agent inbox proposals and their operator acceptance/rejection status."""
        with self.ledger.transaction(write=False) as db:
            return self._list_agent_inbox_in_tx(db, target, public_only=public_only)

    def _list_agent_inbox_in_tx(self, db: sqlite3.Connection, target: str | None = None, *,
                                public_only: bool = False) -> list[dict[str, Any]]:
        if not has_table(db, "agent_inbox"):
            return []
        notes_join = ("LEFT JOIN agent_inbox_public_notes n ON n.proposal_id=i.id"
                      if has_table(db, "agent_inbox_public_notes") else "")
        notes_col = "n.public_note" if notes_join else "NULL AS public_note"
        query = f"""SELECT i.*, d.decision, d.reason AS decision_reason, d.accepted_id, d.decided_at, {notes_col}
            FROM agent_inbox i LEFT JOIN agent_inbox_decisions d ON d.proposal_id=i.id {notes_join}"""
        params: tuple[Any, ...] = ()
        if target is not None:
            query += " WHERE i.target=?"
            params = (target,)
        query += " ORDER BY i.rowid"
        entries: list[dict[str, Any]] = []
        for row in db.execute(query, params):
            if public_only:
                if row["kind"] == "plan_proposal" and not self._is_question_public(db, row["target"]):
                    continue
                if row["kind"] == "candidate_proposal":
                    c_row = self._get_campaign(db, row["target"])
                    inc, _ = self._incumbent(db, c_row)
                    try:
                        self._require_public(db, c_row, inc)
                    except RIError:
                        continue
                entries.append({
                    "id": row["id"], "kind": row["kind"], "target": row["target"],
                    "payload": from_json(row["payload"]), "created_at": row["created_at"],
                    "status": row["decision"] or "PENDING",
                    "public_note": row["public_note"],
                    "accepted_id": row["accepted_id"], "decided_at": row["decided_at"],
                })
            else:
                entries.append({
                    "id": row["id"], "kind": row["kind"], "target": row["target"],
                    "payload": from_json(row["payload"]), "created_at": row["created_at"],
                    "status": row["decision"] or "PENDING",
                    "decision_reason": row["decision_reason"],
                    "public_note": row["public_note"],
                    "accepted_id": row["accepted_id"], "decided_at": row["decided_at"],
                })
        return entries

    def accept_agent_proposal(self, proposal_id: str, key: bytes, *,
                              reason: str = "operator approved",
                              public_note: str | None = None) -> dict[str, Any]:
        """Atomically authorize, create authoritative plan/trial, and record ACCEPTED in one write tx (F71)."""
        from .discovery import Discovery, ResearchPlan, ValidationContract

        self.initialize()
        discovery = Discovery(self.ledger)
        authority = validate_key(key)
        reason = required(reason)
        cleaned_note = None if public_note is None else required(public_note)
        with self.ledger.transaction() as db:
            item = db.execute("SELECT * FROM agent_inbox WHERE id=?", (proposal_id,)).fetchone()
            if item is None:
                raise RIError("unknown agent inbox proposal")
            kind, target, payload = str(item["kind"]), str(item["target"]), from_json(item["payload"])
            if kind == "candidate_proposal":
                self._authority(self._get_campaign(db, target), key)
            else:
                self._verify_question_authority(db, target, authority)
            existing = db.execute("SELECT * FROM agent_inbox_decisions WHERE proposal_id=?",
                                  (proposal_id,)).fetchone()
            if existing is not None:
                if existing["decision"] == "ACCEPTED":
                    return {"proposal_id": proposal_id, "decision": "ACCEPTED",
                            "accepted_id": existing["accepted_id"], "reason": existing["reason"],
                            "idempotent": True}
                raise RIError("agent inbox proposal was already rejected")
            if kind == "candidate_proposal":
                accepted_id = self._propose_in_tx(
                    db, target, validate_config(canonical(payload["candidate"]).encode()), payload["rationale"],
                    expected=payload["expected"], expected_revision=payload["expected_revision"],
                )
            else:
                raw_val = payload.get("validation")
                val = None
                if isinstance(raw_val, dict):
                    val = ValidationContract(
                        str(raw_val["metric"]), float(raw_val["support_at_least"]), float(raw_val["oppose_at_most"]),
                        unit=raw_val.get("unit"), direction=raw_val.get("direction"),
                        aggregation=str(raw_val.get("aggregation", "min_paired_signed_effect")),
                    )
                accepted_id = discovery._plan_in_tx(
                    db, target,
                    ResearchPlan(payload["hypothesis"], payload["task"], payload["discriminator"], payload["fidelity"],
                                 payload["expected_information"], payload["research_value"], payload["cost_ms"]),
                    validation=val,
                )
            now = self.ledger.clock()
            db.execute("INSERT INTO agent_inbox_decisions VALUES (?, 'ACCEPTED', ?, ?, ?)",
                       (proposal_id, reason, accepted_id, now))
            if cleaned_note is not None:
                db.execute("INSERT INTO agent_inbox_public_notes VALUES (?, ?) ON CONFLICT DO NOTHING",
                           (proposal_id, cleaned_note))
            return {"proposal_id": proposal_id, "decision": "ACCEPTED", "accepted_id": accepted_id,
                    "reason": reason, "public_note": cleaned_note, "idempotent": False}

    def reject_agent_proposal(self, proposal_id: str, key: bytes, reason: str, *,
                              public_note: str | None = None) -> dict[str, Any]:
        """Atomically reject an Agent inbox proposal with internal reason and optional public_note."""
        self.initialize()
        authority = validate_key(key)
        reason = required(reason)
        cleaned_note = None if public_note is None else required(public_note)
        with self.ledger.transaction() as db:
            item = db.execute("SELECT * FROM agent_inbox WHERE id=?", (proposal_id,)).fetchone()
            if item is None:
                raise RIError("unknown agent inbox proposal")
            if item["kind"] == "candidate_proposal":
                self._authority(self._get_campaign(db, item["target"]), key)
            else:
                self._verify_question_authority(db, str(item["target"]), authority)
            existing = db.execute("SELECT * FROM agent_inbox_decisions WHERE proposal_id=?",
                                  (proposal_id,)).fetchone()
            if existing is not None:
                if existing["decision"] == "REJECTED":
                    return {"proposal_id": proposal_id, "decision": "REJECTED",
                            "reason": existing["reason"], "idempotent": True}
                raise RIError("agent inbox proposal was already accepted")
            now = self.ledger.clock()
            db.execute("INSERT INTO agent_inbox_decisions VALUES (?, 'REJECTED', ?, NULL, ?)",
                       (proposal_id, reason, now))
            if cleaned_note is not None:
                db.execute("INSERT INTO agent_inbox_public_notes VALUES (?, ?) ON CONFLICT DO NOTHING",
                           (proposal_id, cleaned_note))
            return {"proposal_id": proposal_id, "decision": "REJECTED", "reason": reason,
                    "public_note": cleaned_note, "idempotent": False}

    @staticmethod
    def _data_purpose(db: sqlite3.Connection, campaign: str) -> DataPurpose:
        if has_table(db, "campaign_data_purposes"):
            row = db.execute("SELECT purpose FROM campaign_data_purposes WHERE campaign=?", (campaign,)).fetchone()
            if row is not None:
                return DataPurpose(row["purpose"])
        return DataPurpose.SEARCH

    @staticmethod
    def _bind_data_role(db: sqlite3.Connection, grant: str, dataset: str, purpose: DataPurpose,
                        seeds: tuple[int, ...]) -> None:
        role = db.execute("SELECT purpose FROM grant_data_roles WHERE grant_id=? AND dataset=?",
                          (grant, dataset)).fetchone()
        if role is not None and role["purpose"] != purpose:
            raise RIError("dataset is already frozen for a different research purpose")
        db.execute("INSERT INTO grant_data_roles VALUES (?, ?, ?) ON CONFLICT DO NOTHING", (grant, dataset, purpose))
        for seed in seeds:
            use = db.execute("SELECT purpose FROM grant_seed_roles WHERE grant_id=? AND seed=?", (grant, seed)).fetchone()
            if use is not None and use["purpose"] != purpose:
                raise RIError("seed is already frozen for a different research purpose")
            db.execute("INSERT INTO grant_seed_roles VALUES (?, ?, ?) ON CONFLICT DO NOTHING", (grant, seed, purpose))

    @staticmethod
    def _classify(db: sqlite3.Connection, artifact: str, rank: int) -> None:
        db.execute("INSERT INTO artifact_sensitivity VALUES (?, ?) ON CONFLICT DO NOTHING", (artifact, rank))

    @staticmethod
    def _artifact_rank(db: sqlite3.Connection, artifact: str) -> int | None:
        if not has_table(db, "artifact_sensitivity"):
            return None
        if has_table(db, "artifact_dependencies"):
            level = db.execute("""WITH RECURSIVE ancestry(id) AS (SELECT ? UNION
                SELECT d.source FROM artifact_dependencies d JOIN ancestry a ON d.derived=a.id)
                SELECT MAX(s.rank) FROM artifact_sensitivity s JOIN ancestry a ON s.artifact=a.id""",
                               (artifact,)).fetchone()[0]
        else:
            level = db.execute("SELECT MAX(rank) FROM artifact_sensitivity WHERE artifact=?",
                               (artifact,)).fetchone()[0]
        return int(level) if level is not None else None

    @staticmethod
    def _sensitivity(db: sqlite3.Connection, campaign: sqlite3.Row, *artifacts: str) -> int:
        rank = list(Sensitivity).index(Sensitivity(campaign["sensitivity"]))
        for asset in (campaign["dataset"], campaign["evaluator"], *artifacts):
            level = Campaigns._artifact_rank(db, asset)
            if level is not None:
                rank = max(rank, level)
        return rank

    def _require_public(self, db: sqlite3.Connection, campaign: sqlite3.Row, *artifacts: str) -> None:
        qrow = db.execute("SELECT question FROM hypotheses WHERE id=?", (campaign["hypothesis"],)).fetchone()
        if (qrow is None or not self._is_question_public(db, str(qrow["question"]))
                or self._data_purpose(db, campaign["id"]) == DataPurpose.FINAL_HOLDOUT
                or self._sensitivity(db, campaign, *artifacts) != 0):
            raise RIError("external Agent briefs require a PUBLIC question, PUBLIC campaign and non-holdout inputs")

    @staticmethod
    def _git_policy(db: sqlite3.Connection, campaign: str) -> sqlite3.Row | None:
        if not has_table(db, "campaign_git_policies"):
            return None
        return cast(sqlite3.Row | None, db.execute("SELECT * FROM campaign_git_policies WHERE campaign=?",
                                                   (campaign,)).fetchone())

    def _verify_engineering(self, db: sqlite3.Connection, campaign: sqlite3.Row, proposal: sqlite3.Row,
                            key: bytes, execution: dict[str, str]) -> None:
        policy = self._git_policy(db, campaign["id"])
        if policy is None:
            return
        if execution.get("sandbox") != policy["provider"]:
            raise RIError("sandbox manifest differs from the frozen Git policy")
        approval = db.execute("SELECT receipt, signature FROM git_candidate_approvals WHERE trial=?",
                              (proposal["id"],)).fetchone()
        if approval is None:
            raise RIError("Git candidate has no authenticated EI approval")
        self.ledger._read(db, approval["receipt"])
        material = canonical(["git-ei-v1", proposal["id"], approval["receipt"]]).encode()
        if not hmac.compare_digest(approval["signature"], hmac.digest(key, material, "sha256").hex()):
            raise RIError("Git candidate engineering approval authentication failed")

    @staticmethod
    def _closed(db: sqlite3.Connection, row: sqlite3.Row, now: float) -> bool:
        return now >= row["deadline"] or db.execute(
            "SELECT 1 FROM campaign_stops WHERE campaign=?", (row["id"],)
        ).fetchone() is not None

    @staticmethod
    def _authority(row: sqlite3.Row, key: bytes) -> None:
        if not hmac.compare_digest(row["authority"], validate_key(key)):
            raise RIError("incorrect campaign authority")

    @staticmethod
    def _incumbent(db: sqlite3.Connection, row: sqlite3.Row) -> tuple[str, int]:
        last = db.execute("SELECT after, sequence FROM campaign_promotions WHERE campaign=? "
                          "ORDER BY sequence DESC LIMIT 1", (row["id"],)).fetchone()
        return (str(row["initial"]), 0) if last is None else (str(last["after"]), int(last["sequence"]))

    def _matches_incumbent(self, db: sqlite3.Connection, row: sqlite3.Row, proposal: sqlite3.Row) -> bool:
        incumbent = self._incumbent(db, row)
        return incumbent == (proposal["baseline"], proposal["baseline_revision"])

    def _grant_budget(self, db: sqlite3.Connection, grant: str, now: float) -> tuple[int, int]:
        reserved = charged = 0
        for row in db.execute("SELECT c.id FROM campaigns c JOIN hypothesis_grants h "
                              "ON h.hypothesis=c.hypothesis WHERE h.grant_id=?", (grant,)):
            active, settled = self._budget(db, row["id"], now)
            reserved += active
            charged += settled
        return reserved, charged

    @staticmethod
    def _budget(db: sqlite3.Connection, campaign: str, now: float = 0) -> tuple[int, int]:
        counts = db.execute("""SELECT
            COALESCE(SUM(CASE WHEN s.run IS NULL AND r.expires > ? THEN r.reserved_ms END),0),
            COALESCE(SUM(COALESCE(MAX(s.charged_ms, COALESCE(l.observed_ms, 0)),
                         CASE WHEN r.expires <= ? THEN r.reserved_ms END)),0)
            FROM campaign_runs r JOIN campaign_proposals p ON p.id=r.trial
            LEFT JOIN campaign_settlements s ON s.run=r.id LEFT JOIN campaign_late_receipts l ON l.run=r.id
            WHERE p.campaign=?""",
                            (now, now, campaign)).fetchone()
        return int(counts[0]), int(counts[1])

    @staticmethod
    def _reap(db: sqlite3.Connection, campaign: str, now: float) -> None:
        db.execute("""INSERT INTO campaign_settlements (run, charged_ms, decision, disposition)
            SELECT r.id, r.reserved_ms, 'BLOCKED', 'EXPIRED' FROM campaign_runs r
            JOIN campaign_proposals p ON p.id=r.trial LEFT JOIN campaign_settlements s ON s.run=r.id
            WHERE p.campaign=? AND r.expires<=? AND s.run IS NULL""", (campaign, now))

    @staticmethod
    def _get_campaign(db: sqlite3.Connection, key: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM campaigns WHERE id=?", (key,)).fetchone()
        if row is None:
            raise RIError("unknown campaign")
        if identity(["campaign-v1", *tuple(row)[1:]]) != key:
            raise RIError("campaign identity mismatch")
        return cast(sqlite3.Row, row)

    @staticmethod
    def _get_trial(db: sqlite3.Connection, key: str) -> sqlite3.Row:
        if has_table(db, "proposal_revisions"):
            query = ("SELECT p.*, r.sequence AS baseline_revision FROM campaign_proposals p "
                     "LEFT JOIN proposal_revisions r ON p.id=r.trial WHERE p.id=?")
        else:
            query = "SELECT p.*, NULL AS baseline_revision FROM campaign_proposals p WHERE p.id=?"
        row = db.execute(query, (key,)).fetchone()
        if row is None:
            raise RIError("unknown trial or trial identity mismatch")
        revision = row["baseline_revision"]
        components = (["campaign-trial-v1", row["campaign"], row["baseline"], row["candidate"]] if revision is None
                      else ["campaign-trial-v2", row["campaign"], row["baseline"], revision, row["candidate"]])
        if identity(components) != key:
            raise RIError("unknown trial or trial identity mismatch")
        return cast(sqlite3.Row, row)


def validate_config(raw: bytes) -> bytes:
    config = from_json(raw)
    if not isinstance(config, dict):
        raise RIError("candidate configuration must be a JSON object")
    return canonical(config).encode()


def has_table(db: sqlite3.Connection, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None
