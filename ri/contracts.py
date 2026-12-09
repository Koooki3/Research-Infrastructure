from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

MAX_ARTIFACT_BYTES = 1024 * 1024


class RIError(ValueError):
    pass


class Decision(StrEnum):
    PROMOTE = "PROMOTE"
    REJECT = "REJECT"
    INCONCLUSIVE = "INCONCLUSIVE"
    FALSIFIED = "FALSIFIED"
    INVALID = "INVALID"
    BLOCKED = "BLOCKED"


def canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True,
                      separators=(",", ":"))


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def identity(value: object) -> str:
    return digest(canonical(value).encode())


def from_json(raw: str | bytes) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise RIError(f"duplicate JSON field: {key}")
            result[key] = value
        return result

    def invalid(value: str) -> Any:
        raise RIError(f"invalid JSON number: {value}")

    def finite(value: str) -> float:
        parsed = float(value)
        if not math.isfinite(parsed):
            raise RIError("non-finite JSON number")
        return parsed

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid, parse_float=finite)


def read_artifact(path: Path) -> bytes:
    with path.open("rb") as stream:
        content = stream.read(MAX_ARTIFACT_BYTES + 1)
    if len(content) > MAX_ARTIFACT_BYTES:
        raise RIError("artifact exceeds 1 MiB")
    return content


def integer(value: object, lo: int, hi: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
        raise RIError(f"expected integer in [{lo}, {hi}]")
    return value


def number(value: object) -> float:
    if not isinstance(value, (float, int)) or isinstance(value, bool):
        raise RIError("expected a finite number")
    if not -1e100 <= value <= 1e100 or not math.isfinite(value):
        raise RIError("number outside the supported finite range")
    return float(value)


@dataclass(frozen=True)
class Protocol:
    seeds: tuple[int, ...]
    direction: str
    promote_delta: float
    falsify_delta: float | None
    attempts: int
    budget_seconds: int
    timeout_seconds: int

    @classmethod
    def parse(cls, value: object) -> Protocol:
        if not isinstance(value, dict) or set(value) != set(cls.__dataclass_fields__):
            raise RIError("protocol fields do not match the contract")
        seeds = value["seeds"]
        if not isinstance(seeds, (list, tuple)) or not 2 <= len(seeds) <= 64:
            raise RIError("provide 2 to 64 distinct seeds")
        parsed = tuple(sorted(integer(seed, 0, 2**32 - 1) for seed in seeds))
        if len(set(parsed)) != len(parsed):
            raise RIError("seeds must be distinct")
        direction = value["direction"]
        if direction not in ("max", "min"):
            raise RIError("direction must be max or min")
        promote = number(value["promote_delta"])
        falsify = (None if value["falsify_delta"] is None
                   else number(value["falsify_delta"]))
        if promote <= 0 or (falsify is not None and falsify >= 0):
            raise RIError("promote_delta must be positive and falsify_delta negative")
        attempts = integer(value["attempts"], 1, 10)
        timeout = integer(value["timeout_seconds"], 1, 600)
        budget = integer(value["budget_seconds"], timeout, 6000)
        return cls(parsed, direction, promote, falsify, attempts, budget, timeout)

    def decide(self, scores: dict[int, tuple[float, float]]) -> Decision:
        if set(scores) != set(self.seeds):
            return Decision.INVALID
        factor = 1 if self.direction == "max" else -1
        deltas = [factor * (number(candidate) - number(baseline))
                  for baseline, candidate in scores.values()]
        if min(deltas) >= self.promote_delta:
            return Decision.PROMOTE
        if self.falsify_delta is not None and max(deltas) <= self.falsify_delta:
            return Decision.FALSIFIED
        if max(deltas) <= 0:
            return Decision.REJECT
        return Decision.INCONCLUSIVE


AGGREGATIONS = ("min_paired_signed_effect", "mean_paired_signed_effect", "median_paired_signed_effect")
QUANTIFIER_FOR_AGGREGATION = {
    "min_paired_signed_effect": "all_tested_paired_seeds",
    "mean_paired_signed_effect": "tested_split_mean",
    "median_paired_signed_effect": "tested_split_median",
}


@dataclass(frozen=True)
class MetricContract:
    name: str
    unit: str
    direction: str
    aggregation: str = "min_paired_signed_effect"

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not 1 <= len(self.name.strip()) <= 128:
            raise RIError("metric name must be 1 to 128 characters")
        if not isinstance(self.unit, str) or not 1 <= len(self.unit.strip()) <= 64:
            raise RIError("metric unit must be 1 to 64 characters")
        if self.direction not in ("max", "min"):
            raise RIError("metric direction must be max or min")
        if self.aggregation not in AGGREGATIONS:
            raise RIError("unknown metric aggregation")

    @classmethod
    def parse(cls, value: object) -> MetricContract:
        if isinstance(value, cls):
            return cls(value.name.strip(), value.unit.strip(), value.direction, value.aggregation)
        if not isinstance(value, dict) or not set(value).issubset({"name", "unit", "direction", "aggregation"}):
            raise RIError("metric contract fields do not match the contract")
        if not {"name", "unit", "direction"}.issubset(value):
            raise RIError("metric contract requires name, unit and direction")
        return cls(
            str(value["name"]).strip() if isinstance(value["name"], str) else "",
            str(value["unit"]).strip() if isinstance(value["unit"], str) else "",
            value["direction"] if isinstance(value["direction"], str) else "",
            value.get("aggregation", "min_paired_signed_effect")
            if isinstance(value.get("aggregation", "min_paired_signed_effect"), str) else "",
        )

    def as_dict(self) -> dict[str, str]:
        return {"name": self.name, "unit": self.unit, "direction": self.direction, "aggregation": self.aggregation}


@dataclass(frozen=True)
class Lease:
    trial: str
    generation: int
    token: str
    expires_at: float
