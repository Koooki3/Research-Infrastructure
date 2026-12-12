from __future__ import annotations

import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

from .contracts import (MAX_ARTIFACT_BYTES, Decision, Lease, Protocol, RIError,
                        canonical, digest, from_json, identity)

SCHEMA = (
    "CREATE TABLE settings (profile TEXT NOT NULL)",
    "CREATE TABLE artifacts (id TEXT PRIMARY KEY, content BLOB NOT NULL)",
    "CREATE TABLE questions (id TEXT PRIMARY KEY, statement TEXT NOT NULL)",
    """CREATE TABLE hypotheses (id TEXT PRIMARY KEY, question TEXT NOT NULL REFERENCES questions,
       parent TEXT REFERENCES hypotheses, prediction TEXT NOT NULL, falsifier TEXT NOT NULL,
       alternative TEXT NOT NULL)""",
    """CREATE TABLE trials (id TEXT PRIMARY KEY, hypothesis TEXT NOT NULL REFERENCES hypotheses,
       spec TEXT NOT NULL, evaluator TEXT NOT NULL REFERENCES artifacts,
       dataset TEXT NOT NULL REFERENCES artifacts, baseline TEXT NOT NULL REFERENCES artifacts,
       candidate TEXT NOT NULL REFERENCES artifacts)""",
    """CREATE TABLE attempts (trial TEXT NOT NULL REFERENCES trials, generation INTEGER NOT NULL,
       token TEXT NOT NULL UNIQUE, expires REAL NOT NULL, worker TEXT NOT NULL,
       PRIMARY KEY (trial, generation))""",
    """CREATE TABLE results (trial TEXT PRIMARY KEY REFERENCES trials, generation INTEGER NOT NULL,
       decision TEXT NOT NULL, evidence TEXT NOT NULL REFERENCES artifacts,
       FOREIGN KEY (trial, generation) REFERENCES attempts)""",
)
TABLES = ("settings", "artifacts", "questions", "hypotheses", "trials", "attempts", "results")
PROFILES = ("theory", "algorithm", "simulation", "physical")
LEDGER_VERSIONS = (1, 2, 3, 4, 5)


class Ledger:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path = path.resolve()
        self.clock = clock

    @contextmanager
    def transaction(self, *, create: bool = False, write: bool = True
                    ) -> Iterator[sqlite3.Connection]:
        mode = "rwc" if create else ("rw" if write else "ro")
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True,
                                     isolation_level=None, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                if not create and db.execute("PRAGMA user_version").fetchone()[0] not in LEDGER_VERSIONS:
                    raise RIError("unsupported or uninitialized RI ledger")
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def init(self, profile: str) -> None:
        if profile not in PROFILES:
            raise RIError("unknown profile")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction(create=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version in LEDGER_VERSIONS and db.execute("SELECT profile FROM settings").fetchone()[0] == profile:
                return
            if version or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise RIError("refusing to initialize over an existing database")
            for sql in SCHEMA:
                db.execute(sql)
            for table in TABLES:
                for operation in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER {table}_{operation} BEFORE {operation} ON {table}
                                   BEGIN SELECT RAISE(ABORT, 'append-only'); END""")
            db.execute("INSERT INTO settings VALUES (?)", (profile,))
            db.execute("PRAGMA user_version = 1")

    def question(self, statement: str) -> str:
        statement = required(statement)
        key = identity(["question", statement])
        with self.transaction() as db:
            db.execute("INSERT INTO questions VALUES (?, ?) ON CONFLICT(id) DO NOTHING",
                       (key, statement))
        return key

    def hypothesis(self, question: str, prediction: str, falsifier: str, alternative: str,
                   parent: str | None = None) -> str:
        values = (question, parent, required(prediction), required(falsifier), required(alternative))
        key = identity(["hypothesis", *values])
        with self.transaction() as db:
            if parent is not None and not db.execute(
                "SELECT 1 FROM hypotheses WHERE id=? AND question=?", (parent, question)
            ).fetchone():
                raise RIError("parent hypothesis must belong to the same question")
            db.execute("INSERT INTO hypotheses VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
                       (key, *values))
        return key

    def freeze(self, hypothesis: str, protocol: Protocol, *, evaluator: bytes, dataset: bytes,
               baseline: bytes, candidate: bytes) -> str:
        protocol = Protocol.parse(asdict(protocol))
        if baseline == candidate:
            raise RIError("baseline and candidate bytes must differ")
        with self.transaction() as db:
            profile = db.execute("SELECT profile FROM settings").fetchone()[0]
            if profile != "algorithm":
                raise RIError("local experimental execution currently requires the algorithm profile")
            artifacts = tuple(self._put(db, data) for data in
                              (evaluator, dataset, baseline, candidate))
            spec = canonical(asdict(protocol))
            key = identity(["local-json-v1", hypothesis, spec, *artifacts])
            db.execute("INSERT INTO trials VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
                       (key, hypothesis, spec, *artifacts))
        return key

    @staticmethod
    def _put(db: sqlite3.Connection, content: bytes) -> str:
        if len(content) > MAX_ARTIFACT_BYTES:
            raise RIError("artifact exceeds 1 MiB")
        key = digest(content)
        db.execute("INSERT INTO artifacts VALUES (?, ?) ON CONFLICT(id) DO NOTHING", (key, content))
        return key

    @staticmethod
    def _read(db: sqlite3.Connection, key: str) -> bytes:
        row = db.execute("SELECT content FROM artifacts WHERE id=?", (key,)).fetchone()
        if row is None or digest(row[0]) != key:
            raise RIError("artifact missing or digest mismatch")
        return bytes(row[0])

    @staticmethod
    def _trial(db: sqlite3.Connection, key: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM trials WHERE id=?", (key,)).fetchone()
        if row is None:
            raise RIError("unknown trial")
        actual = identity(["local-json-v1", row["hypothesis"], row["spec"], row["evaluator"],
                           row["dataset"], row["baseline"], row["candidate"]])
        if actual != key:
            raise RIError("trial identity mismatch")
        return cast(sqlite3.Row, row)

    def inputs(self, key: str) -> tuple[Protocol, dict[str, bytes]]:
        with self.transaction(write=False) as db:
            row = self._trial(db, key)
            return Protocol.parse(from_json(row["spec"])), {
                name: self._read(db, row[name]) for name in
                ("evaluator", "dataset", "baseline", "candidate")
            }

    @staticmethod
    def _last(db: sqlite3.Connection, key: str) -> sqlite3.Row | None:
        row = db.execute("SELECT * FROM attempts WHERE trial=? ORDER BY generation DESC LIMIT 1",
                         (key,)).fetchone()
        return cast(sqlite3.Row | None, row)

    @staticmethod
    def _state(db: sqlite3.Connection, key: str, spec: Protocol, last: sqlite3.Row | None,
               now: float) -> str:
        result = db.execute("SELECT decision FROM results WHERE trial=?", (key,)).fetchone()
        if result is not None:
            return str(result[0])
        if last is None:
            return "PENDING"
        if last["expires"] > now:
            return "RUNNING"
        if last["generation"] >= min(spec.attempts, spec.budget_seconds // spec.timeout_seconds):
            return Decision.BLOCKED
        return "PENDING"

    def acquire(self, key: str, worker: str) -> Lease | None:
        with self.transaction() as db:
            row = self._trial(db, key)
            spec = Protocol.parse(from_json(row["spec"]))
            last = self._last(db, key)
            now = self.clock()
            if self._state(db, key, spec, last, now) != "PENDING":
                return None
            generation = 1 if last is None else last["generation"] + 1
            lease = Lease(key, generation, secrets.token_hex(32), now + spec.timeout_seconds + 5)
            db.execute("INSERT INTO attempts VALUES (?, ?, ?, ?, ?)",
                       (key, generation, lease.token, lease.expires_at, required(worker)))
            return lease

    def complete(self, lease: Lease, observations: bytes) -> Decision:
        from .runner import adjudicate

        with self.transaction() as db:
            row = self._trial(db, lease.trial)
            last = self._last(db, lease.trial)
            if (last is None or last["generation"] != lease.generation
                    or not secrets.compare_digest(last["token"], lease.token)):
                raise RIError("lease is expired or fenced")
            existing = db.execute("SELECT generation, decision, evidence FROM results WHERE trial=?",
                                  (lease.trial,)).fetchone()
            if existing is not None:
                if (existing["generation"] != lease.generation
                        or self._read(db, existing["evidence"]) != observations):
                    raise RIError("completed trial evidence cannot be replaced")
                return Decision(existing["decision"])
            if last["expires"] <= self.clock():
                raise RIError("lease is expired or fenced")
            if not isinstance(from_json(observations), dict):
                raise RIError("observation must be a JSON object")
            protocol = Protocol.parse(from_json(row["spec"]))
            decision = adjudicate(protocol, observations)
            evidence = self._put(db, observations)
            db.execute("INSERT INTO results VALUES (?, ?, ?, ?)",
                       (lease.trial, lease.generation, decision, evidence))
            return decision

    def status(self) -> dict[str, Any]:
        with self.transaction(write=False) as db:
            now = self.clock()
            decisions = {
                str(r["trial"]): str(r["decision"])
                for r in db.execute("SELECT trial, decision FROM results")
            }
            latest_attempts: dict[str, tuple[int, float]] = {}
            for a in db.execute(
                "SELECT trial, generation, expires FROM attempts ORDER BY trial, generation DESC"
            ):
                tid = str(a["trial"])
                if tid not in latest_attempts:
                    latest_attempts[tid] = (int(a["generation"]), float(a["expires"]))
            trials = []
            for row in db.execute("SELECT id, spec FROM trials ORDER BY id"):
                tid = str(row["id"])
                if tid in decisions:
                    st: str = decisions[tid]
                elif tid not in latest_attempts:
                    st = "PENDING"
                else:
                    gen, expires = latest_attempts[tid]
                    if expires > now:
                        st = "RUNNING"
                    else:
                        spec = Protocol.parse(from_json(row["spec"]))
                        st = (Decision.BLOCKED if gen >= min(spec.attempts, spec.budget_seconds // spec.timeout_seconds)
                              else "PENDING")
                trials.append({"id": tid, "state": st})
            return {"profile": db.execute("SELECT profile FROM settings").fetchone()[0],
                    "questions": [dict(row) for row in db.execute("SELECT * FROM questions ORDER BY id")],
                    "hypotheses": [dict(row) for row in db.execute("SELECT * FROM hypotheses ORDER BY id")],
                    "trials": trials}

    def evidence(self, key: str) -> dict[str, Any]:
        from .runner import adjudicate

        with self.transaction(write=False) as db:
            trial = dict(self._trial(db, key))
            trial["spec"] = from_json(trial["spec"])
            for name in ("evaluator", "dataset", "baseline", "candidate"):
                self._read(db, trial[name])
            result = db.execute("SELECT * FROM results WHERE trial=?", (key,)).fetchone()
            attempts = [dict(row) for row in db.execute(
                "SELECT generation, expires, worker FROM attempts WHERE trial=? ORDER BY generation", (key,)
            )]
            if result is None:
                return {"trial": trial, "attempts": attempts, "result": None, "provenance": "UNATTESTED"}
            raw = self._read(db, result["evidence"])
            if adjudicate(Protocol.parse(trial["spec"]), raw) != result["decision"]:
                raise RIError("recorded decision diverges from evidence")
            return {"trial": trial, "attempts": attempts, "result": dict(result), "provenance": "UNATTESTED",
                    "observation": from_json(raw)}


def required(text: str) -> str:
    text = text.strip()
    if not 1 <= len(text) <= 4096:
        raise RIError("expected 1 to 4096 characters")
    return text
