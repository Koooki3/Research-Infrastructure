"""Offline, advisory replay of paired exploratory studies. No ledger access."""
import hashlib
import os
from collections.abc import Iterable
from decimal import Context, Decimal
from pathlib import Path
from typing import Any

from .contracts import MetricContract, RIError, digest, from_json, identity, integer, number, read_artifact

STORY = ("objective constraint assumptions derivation observable hypothesis alternative "
         "falsifier method baseline closest_work contribution limits risk mitigation "
         "power stop_rule module hardware revision")
ASSETS = "code data evaluator ei"


def _fields(row: Any, keys: str, prose: str = "") -> None:
    if not isinstance(row, dict) or set(row) != set((keys + " " + prose).split()):
        raise RIError(f"expected fields {keys} {prose}")
    for key in prose.split():
        value = row[key]
        if not isinstance(value, str) or not value.strip() or not value.isprintable():
            raise RIError(f"invalid {key}")


def _batch(values: Any, seen: set[int]) -> list[int]:
    if not isinstance(values, list) or len(values) < 2:
        raise RIError("need at least two paired seeds")
    for seed in values:
        integer(seed, 0, 2**63 - 1)
        if seed in seen:
            raise RIError("reused seed")
        seen.add(seed)
    return values


def replay(paths: list[Path], assets: Iterable[Path], checkpoint: str | None) -> dict[str, Any]:
    # Parsed values span at most 101 integral and 324 fractional places.
    subtract = Context(prec=426, Emin=-999, Emax=999).subtract

    def _value(value: Any) -> Decimal:
        number(value)
        return Decimal(value if type(value) is int else str(value))

    available = {}
    for path in assets:
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            available[hashlib.file_digest(stream, "sha256").hexdigest()] = (path, before)

    def require_asset(key: Any) -> None:
        if not isinstance(key, str) or key not in available:
            raise RIError("missing or changed asset")

    seen: set[int] = set()
    runs: set[str] = set()
    history = []
    head = None
    closed = True
    matched = checkpoint is None
    for round_number, path in enumerate(paths, 1):
        if not closed:
            raise RIError("review the previous round first")
        row = from_json(read_artifact(path))
        _fields(row, "plan attempts review")
        plan = row["plan"]
        extra = " controls" if isinstance(plan, dict) and "controls" in plan else ""
        _fields(plan, "parent metric min_effect primary confirm budget_ms max_attempts " + ASSETS + extra, STORY)
        controls = plan.get("controls", [])
        if extra and (not isinstance(controls, list) or not controls or any(
                not isinstance(c, str) or not c.isidentifier() or c in ("baseline", "candidate", "seed")
                for c in controls) or len(set(controls)) != len(controls)):
            raise RIError("expected unique named controls")
        references: dict[int, list[Decimal]] = {}
        if plan["parent"] != head:
            raise RIError("round parent mismatch")
        for name in ASSETS.split():
            require_asset(plan[name])
        metric = MetricContract.parse(plan["metric"])
        threshold = _value(plan["min_effect"])
        if threshold <= 0 or metric.aggregation != "min_paired_signed_effect":
            raise RIError("require a positive minimum paired improvement")
        batches = {key: _batch(plan[key], seen) for key in ("primary", "confirm")}
        budget = integer(plan["budget_ms"], 1, 2**63 - 1)
        limit = integer(plan["max_attempts"], 1, 2**31 - 1)
        head = identity(plan)
        matched |= checkpoint == head
        attempts = row["attempts"]
        if not isinstance(attempts, list):
            raise RIError("expected attempt list")
        spent = 0
        failures: set[str] = set()
        best = None
        score = Decimal(0)
        decisions = []
        stop = None
        for index, receipt in enumerate(attempts, 1):
            require_asset(receipt)
            raw = read_artifact(available[receipt][0])
            if digest(raw) != receipt:
                raise RIError("attempt changed during replay")
            run = from_json(raw)
            _fields(run, "parent candidate cost_ms exit_code failure pairs", "id phase")
            if stop or run["parent"] != head or run["id"] in runs:
                raise RIError("stopped, stale or duplicate attempt")
            runs.add(run["id"])
            candidate = run["candidate"]
            require_asset(candidate)
            phase = run["phase"]
            if phase not in batches or (phase == "confirm" and candidate != best):
                raise RIError("confirmation requires the selected candidate")
            spent += integer(run["cost_ms"], 1, 2**63 - 1)
            failure = run["failure"]
            effect = None
            if integer(run["exit_code"], -2**31, 2**31 - 1):
                if run["pairs"] != [] or failure not in ("environment", "execution", "contamination"):
                    raise RIError("invalid crash record")
                if failure == "contamination" or failure in failures:
                    stop = failure
                failures.add(failure)
                decision = "CRASH"
            else:
                pairs = run["pairs"]
                seeds = batches[phase]
                if failure is not None or not isinstance(pairs, list) or len(pairs) != len(seeds):
                    raise RIError("incomplete paired results")
                names = ["baseline", *controls]
                effects: dict[str, list[Decimal]] = {name: [] for name in names}
                for seed, pair in zip(seeds, pairs, strict=True):
                    if (not isinstance(pair, list) or len(pair) != 3 + len(controls)
                            or type(pair[0]) is not int or pair[0] != seed):
                        raise RIError("pair must match the planned seed order")
                    values = [_value(pair[1]), *map(_value, pair[3:])]
                    if references.setdefault(seed, values) != values:
                        raise RIError("changed reference outcomes for a paired seed")
                    outcome = _value(pair[2])
                    for name, reference in zip(names, values, strict=True):
                        left, right = (outcome, reference) if metric.direction == "max" else (reference, outcome)
                        effects[name].append(subtract(left, right))
                minima = {name: min(values_) for name, values_ in effects.items()}
                effect = min(minima.values())
                decision = "DISCARD"
                if spent > budget:
                    decision = "OVERRUN"
                elif effect >= threshold and (phase == "confirm" or effect > score):
                    if phase == "primary":
                        best, score = candidate, effect
                        decision = "KEEP"
                    else:
                        decision = "REVIEW"
            if phase == "confirm":
                stop = stop or "confirmation"
            if spent >= budget or index >= limit:
                stop = stop or "budget"
            decisions.append(dict(id=run["id"], decision=decision, effect=None if effect is None else float(effect)))
            if controls and effect is not None:
                decisions[-1]["by_reference"] = {k: float(v) for k, v in minima.items()}
                decisions[-1]["below_threshold"] = [k for k, v in minima.items() if v < threshold]
            head = receipt
            matched |= checkpoint == head
        review = row["review"]
        closed = review is not None
        if closed:
            _fields(review, "parent", "decision reason next_step")
            if review["decision"] not in ("RETAIN", "REVISE", "STOP"):
                raise RIError("unknown review decision")
            if review["decision"] == "RETAIN" and (not decisions or decisions[-1]["decision"] != "REVIEW"):
                raise RIError("retention requires successful independent confirmation")
            if review["decision"] != "REVISE" and round_number < len(paths):
                raise RIError("study terminated")
            if review["parent"] != head:
                raise RIError("stale review")
            head = identity(review)
            matched |= checkpoint == head
        history.append(dict(head=head, spent_ms=spent, remaining_ms=max(0, budget - spent),
                            stop=stop, closed=closed, primary_candidate=best, review=review, decisions=decisions,
                            metric=metric.as_dict()))
    if not matched or not history:
        raise RIError("checkpoint missing from history")
    for path, initial in available.values():
        current = path.stat()
        if (not os.path.samestat(initial, current) or initial.st_size != current.st_size
                or initial.st_mtime_ns != current.st_mtime_ns):
            raise RIError("asset changed during replay")
    return {"scope": "EXPLORATORY_ONLY", "rounds": history}
