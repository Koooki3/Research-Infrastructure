"""Frozen, budgeted research campaigns sharing RI's existing artifact ledger."""
from __future__ import annotations

import hmac
import secrets
import sqlite3
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any, cast

from .contracts import Decision, Protocol, RIError, canonical, digest, from_json, identity, integer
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
}


class Sensitivity(StrEnum):
    PUBLIC = "PUBLIC"
    PRIVATE = "PRIVATE"
    RESTRICTED = "RESTRICTED"
    SECRET = "SECRET"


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


class Campaigns:
    def __init__(self, ledger: Ledger):
        self.ledger = ledger

    def initialize(self) -> None:
        """Install an additive schema without rewriting v0.1 rows or evidence."""
        with self.ledger.transaction() as db:
            for table, columns in SCHEMA.items():
                db.execute(f"CREATE TABLE IF NOT EXISTS {table} {columns}")
                for op in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_{op} BEFORE {op} ON {table}
                                   BEGIN SELECT RAISE(ABORT, 'append-only campaign record'); END""")
            db.execute("CREATE INDEX IF NOT EXISTS campaign_proposal_campaign ON campaign_proposals(campaign)")

    def create(self, hypothesis: str, protocol: Protocol, *, evaluator: bytes, dataset: bytes,
               initial: bytes, key: bytes, budget_ms: int, deadline: int,
               sensitivity: Sensitivity = Sensitivity.PRIVATE, parent: str | None = None,
               reason: str = "initial campaign") -> str:
        self.initialize()
        protocol = Protocol.parse(asdict(protocol))
        initial = validate_config(initial)
        from_json(dataset)
        limit = integer(budget_ms, protocol.timeout_seconds * 1000, 86_400_000)
        deadline = integer(deadline, 1, 2**53 - 1)
        authority = validate_key(key)
        sensitivity = Sensitivity(sensitivity)
        reason = required(reason)
        spec = canonical(asdict(protocol))
        with self.ledger.transaction() as db:
            if db.execute("SELECT profile FROM settings").fetchone()[0] != "algorithm":
                raise RIError("local campaign execution requires the algorithm profile")
            if parent is not None:
                previous = self._get_campaign(db, parent)
                if previous["hypothesis"] != hypothesis:
                    raise RIError("revision must remain under the same hypothesis")
                self._authority(previous, key)
                if not db.execute("SELECT 1 FROM campaign_stops WHERE campaign=?", (parent,)).fetchone():
                    raise RIError("stop the prior campaign before revising its contract")
            evaluator_id, data_id, initial_id = (self.ledger._put(db, content) for content in
                                                  (evaluator, dataset, initial))
            contract = evaluator_contract()
            execution_environment = environment_id()
            protocol_id = identity(["local-campaign-protocol-v1", spec, evaluator_id, data_id, contract])
            fields = (hypothesis, spec, protocol_id, evaluator_id, data_id, initial_id,
                      authority, limit, deadline, parent, reason, sensitivity, contract, execution_environment)
            campaign = identity(["campaign-v1", *fields])
            if db.execute("SELECT 1 FROM campaigns WHERE id=?", (campaign,)).fetchone():
                return campaign
            if deadline <= self.ledger.clock():
                raise RIError("campaign deadline must be in the future")
            db.execute("INSERT INTO campaigns VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (campaign, *fields))
        return campaign

    def propose(self, campaign: str, candidate: bytes, rationale: str, *, expected: str,
                engineering: bytes | None = None) -> str:
        candidate = validate_config(candidate)
        with self.ledger.transaction() as db:
            row = self._get_campaign(db, campaign)
            key = identity(["campaign-trial-v1", campaign, expected, digest(candidate)])
            if db.execute("SELECT 1 FROM campaign_proposals WHERE id=?", (key,)).fetchone():
                self._link_engineering(db, key, engineering)
                return key
            self._open(db, row)
            baseline, _ = self._incumbent(db, row)
            if expected != baseline:
                raise RIError("proposal baseline is no longer the incumbent")
            artifact = self.ledger._put(db, candidate)
            if artifact == baseline or validate_config(self.ledger._read(db, baseline)) == candidate:
                raise RIError("candidate must differ from the incumbent configuration")
            db.execute("INSERT INTO campaign_proposals VALUES (?, ?, ?, ?, ?)",
                       (key, campaign, baseline, artifact, required(rationale)))
            self._link_engineering(db, key, engineering)
        return key

    def _link_engineering(self, db: sqlite3.Connection, trial: str, receipt: bytes | None) -> None:
        if receipt is not None:
            artifact = self.ledger._put(db, receipt)
            db.execute("INSERT INTO campaign_engineering VALUES (?, ?) ON CONFLICT DO NOTHING", (trial, artifact))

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
            if row["sensitivity"] != Sensitivity.PUBLIC:
                raise RIError("external Agent briefs require a PUBLIC campaign")
            incumbent, _ = self._incumbent(db, row)
            return {"campaign": campaign, "incumbent": incumbent,
                    "candidate_configuration": from_json(self.ledger._read(db, incumbent)),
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
            return RunInputs(row["id"], Protocol.parse(from_json(row["protocol"])), hashes, assets)

    def acquire(self, trial: str, worker: str, execution: dict[str, str], key: bytes,
                *, reproduce: str | None = None) -> RunLease:
        with self.ledger.transaction() as db:
            proposal = self._get_trial(db, trial)
            row = self._get_campaign(db, proposal["campaign"])
            self._authority(row, key)
            if execution.get("contract") != row["execution_contract"]:
                raise RIError("runner implementation differs from the frozen evaluation contract")
            if reproduce is None and execution.get("environment") != row["search_environment"]:
                raise RIError("search environment differs from the frozen campaign")
            now = self._open(db, row)
            self._reap(db, row["id"], now)
            spec = Protocol.parse(from_json(row["protocol"]))
            reserve = spec.timeout_seconds * 1000
            if now + spec.timeout_seconds > row["deadline"]:
                raise RIError("the frozen attempt window would exceed the campaign deadline")
            reserved, charged = self._budget(db, row["id"])
            if reserve > row["budget_ms"] - reserved - charged:
                raise RIError("campaign budget exhausted")
            runs = db.execute("""SELECT r.*, s.disposition FROM campaign_runs r
                LEFT JOIN campaign_settlements s ON s.run=r.id WHERE r.trial=? ORDER BY generation""",
                              (trial,)).fetchall()
            mode = "search" if reproduce is None else "reproduction"
            if reproduce is not None and not any(
                r["id"] == reproduce and r["disposition"] in ("PROMOTED", "RECORDED", "STALE_INCUMBENT")
                for r in runs if r["mode"] == "search"
            ):
                raise RIError("reproduction requires a settled, valid search run from this trial")
            if any(run["disposition"] is None for run in runs):
                raise RIError("trial already has a live attempt")
            if reproduce is None:
                incumbent, _ = self._incumbent(db, row)
                if incumbent != proposal["baseline"]:
                    raise RIError("proposal baseline is no longer the incumbent")
                attempts = [run for run in runs if run["mode"] == "search"]
                if (len(attempts) >= min(spec.attempts, spec.budget_seconds // spec.timeout_seconds)
                        or any(run["disposition"] not in ("EXPIRED", "RETRYABLE") for run in attempts)):
                    raise RIError("search trial is terminal or out of attempt budget")
            token = secrets.token_hex(32)
            generation = len(runs) + 1
            run_id = run_identity(trial, generation, execution, token)
            db.execute("INSERT INTO campaign_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (run_id, trial, generation, mode, reproduce, required(worker), token,
                        canonical(execution), now + spec.timeout_seconds + 5, reserve))
            return RunLease(run_id, trial, generation, token)

    def settle(self, lease: RunLease, receipt: bytes, key: bytes) -> dict[str, Any]:
        with self.ledger.transaction() as db:
            proposal = self._get_trial(db, lease.trial)
            row = self._get_campaign(db, proposal["campaign"])
            run = db.execute("SELECT * FROM campaign_runs WHERE id=? AND trial=? AND generation=?",
                             (lease.run, lease.trial, lease.generation)).fetchone()
            if run is None or not hmac.compare_digest(lease.token, run["token"]):
                raise RIError("unknown or fenced run lease")
            claim = open_receipt(receipt, key, row["authority"])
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
                    return self._late(db, run, receipt, elapsed)
                if self.ledger._read(db, existing["receipt"]) != receipt:
                    raise RIError("settled run evidence cannot be replaced")
                return dict(existing)
            if self.ledger.clock() >= run["expires"]:
                self._reap(db, row["id"], self.ledger.clock())
                return self._late(db, run, receipt, elapsed)
            disposition = self._disposition(db, row, proposal, run, decision, elapsed, claim["observation"], key)
            charges = max(1, elapsed)
            artifact = self.ledger._put(db, receipt)
            settled = (lease.run, charges, artifact, decision, disposition)
            db.execute("INSERT INTO campaign_settlements VALUES (?, ?, ?, ?, ?)", settled)
            return {"run": lease.run, "charged_ms": charges, "receipt": artifact,
                    "decision": decision, "disposition": disposition}

    def _late(self, db: sqlite3.Connection, run: sqlite3.Row, receipt: bytes, elapsed: int) -> dict[str, Any]:
        earlier = db.execute("SELECT receipt FROM campaign_late_receipts WHERE run=?", (run["id"],)).fetchone()
        if earlier is not None and self.ledger._read(db, earlier["receipt"]) != receipt:
            raise RIError("settled run evidence cannot be replaced")
        artifact = self.ledger._put(db, receipt)
        db.execute("INSERT INTO campaign_late_receipts VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                   (run["id"], artifact, elapsed))
        return {"run": run["id"], "charged_ms": max(run["reserved_ms"], elapsed), "receipt": artifact,
                "decision": Decision.BLOCKED, "disposition": "LATE_EVIDENCE_ONLY"}

    def _disposition(self, db: sqlite3.Connection, row: sqlite3.Row, proposal: sqlite3.Row,
                     run: sqlite3.Row, decision: Decision, elapsed: int, observation: dict[str, Any],
                     key: bytes) -> str:
        if decision == Decision.INVALID:
            return "RETRYABLE" if observation["outcome"] == "timeout" else (
                "BUDGET_OVERRUN" if elapsed > run["reserved_ms"] else "INVALID")
        if elapsed > run["reserved_ms"]:
            return "BUDGET_OVERRUN"
        if run["mode"] == "reproduction":
            original = db.execute("SELECT decision, receipt FROM campaign_settlements WHERE run=?",
                                  (run["original"],)).fetchone()
            prior = open_receipt(self.ledger._read(db, original["receipt"]), key, row["authority"])
            matched = decision == original["decision"] and prior["observation"]["scores"] == observation["scores"]
            return "REPRODUCED" if matched else "DIVERGENT"
        if decision != Decision.PROMOTE:
            return "RECORDED"
        if self._closed(db, row, self.ledger.clock()):
            return "CAMPAIGN_CLOSED"
        incumbent, sequence = self._incumbent(db, row)
        if incumbent != proposal["baseline"]:
            return "STALE_INCUMBENT"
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
            state = ("CLOSED" if self._closed(db, row, now) else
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
                    "budget_ms": row["budget_ms"], "reserved_ms": reserved, "charged_ms": charged,
                    "remaining_ms": remaining, "history": history, "engineering": engineering}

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
            # Raw evaluator stdout/stderr can contain restricted information.
            return {"receipt": artifact, "trial": trial, "run": run,
                    "execution": claim["execution"], "elapsed_ms": claim["elapsed_ms"],
                    "decision": result["decision"], "disposition": result["disposition"]}

    def _open(self, db: sqlite3.Connection, row: sqlite3.Row) -> float:
        now = self.ledger.clock()
        if self._closed(db, row, now):
            raise RIError("campaign stopped or deadline reached")
        return now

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
        row = db.execute("SELECT * FROM campaign_proposals WHERE id=?", (key,)).fetchone()
        if row is None or identity(["campaign-trial-v1", row["campaign"], row["baseline"], row["candidate"]]) != key:
            raise RIError("unknown trial or trial identity mismatch")
        return cast(sqlite3.Row, row)


def validate_config(raw: bytes) -> bytes:
    config = from_json(raw)
    if not isinstance(config, dict):
        raise RIError("candidate configuration must be a JSON object")
    return canonical(config).encode()
