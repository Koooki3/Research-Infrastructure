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


class EngineeringTier(StrEnum):
    """Axis E: Engineering reproducibility (orthogonal to mathematical/scientific validity)."""

    E0_UNVERIFIED = "E0_UNVERIFIED"
    E1_LOGGED = "E1_LOGGED"
    E2_ENV_REPRODUCIBLE = "E2_ENV_REPRODUCIBLE"
    E3_SCORE_REPLAY_VERIFIED = "E3_SCORE_REPLAY_VERIFIED"


class ValidityTier(StrEnum):
    """Axis M: Mathematical or scientific validity of a claim or certificate."""

    M0_HEURISTIC = "M0_HEURISTIC"
    M1_SOLVER_REPORTED = "M1_SOLVER_REPORTED"
    M2_EXACT_CERTIFIED = "M2_EXACT_CERTIFIED"
    M3_COMPLETE_PROOF = "M3_COMPLETE_PROOF"
    M4_KERNEL_VERIFIED = "M4_KERNEL_VERIFIED"


class NoveltyTier(StrEnum):
    """Axis N: Novelty and significance relative to prior literature."""

    N0_UNREVIEWED = "N0_UNREVIEWED"
    N1_KNOWN_REPRODUCTION = "N1_KNOWN_REPRODUCTION"
    N2_ALTERNATIVE_PROOF = "N2_ALTERNATIVE_PROOF"
    N3_CANDIDATE_ORIGINAL = "N3_CANDIDATE_ORIGINAL"
    N4_NOVELTY_CLEARED = "N4_NOVELTY_CLEARED"


VERIFIER_KINDS = ("FORMAL_KERNEL", "PROOF_CHECKER", "EXACT_ARITHMETIC", "EMPIRICAL_PROTOCOL")


def decode_utf8_strict(raw: bytes, *, label: str = "text") -> str:
    """Decode strict UTF-8 text, failing closed on UTF-8/UTF-16/UTF-32 BOMs or embedded NULs (I8)."""
    if raw.startswith(b"\xef\xbb\xbf"):
        raise RIError(f"{label} contains UTF-8 BOM; strict UTF-8 required")
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff", b"\xff\xfe", b"\xfe\xff")):
        raise RIError(f"{label} contains UTF-16/UTF-32 BOM; strict UTF-8 required")
    if b"\x00" in raw:
        raise RIError(f"{label} contains embedded NUL bytes")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise RIError(f"{label} is not valid UTF-8") from error


def canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True,
                      separators=(",", ":"))


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def identity(value: object) -> str:
    return digest(canonical(value).encode())


def from_json(raw: str | bytes | bytearray) -> Any:
    if isinstance(raw, (bytes, bytearray)):
        raw = decode_utf8_strict(bytes(raw), label="JSON")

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


def _is_sha256_hex(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdef" for ch in value)
    )


@dataclass(frozen=True)
class VerificationAttestation:
    """Domain-agnostic 3-axis (E, M, N) attestation with fail-closed anti-conflation (I7)."""

    subject: str
    artifact_sha256: str
    verifier_kind: str
    independent_verifiers: tuple[str, ...]
    assumptions_whitelist: tuple[str, ...]
    semantic_bridge_complete: bool
    engineering: EngineeringTier
    validity: ValidityTier
    novelty: NoveltyTier
    note: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.subject, str) or not 1 <= len(self.subject.strip()) <= 256:
            raise RIError("attestation subject must be 1 to 256 characters")
        if any(ch in self.subject for ch in ("\n", "\r", "\x00")):
            raise RIError("attestation subject must not contain control characters")
        if not _is_sha256_hex(self.artifact_sha256):
            raise RIError("attestation artifact_sha256 must be 64 lowercase hex characters")
        if self.verifier_kind not in VERIFIER_KINDS:
            raise RIError("unknown attestation verifier_kind")
        if (not isinstance(self.independent_verifiers, tuple)
                or not 1 <= len(self.independent_verifiers) <= 32
                or any(not isinstance(v, str) or not 1 <= len(v.strip()) <= 128
                       for v in self.independent_verifiers)):
            raise RIError("attestation requires 1 to 32 non-empty verifier identifiers")
        if any(ch in v for v in self.independent_verifiers for ch in ("\n", "\r", "\x00")):
            raise RIError("attestation independent_verifiers must not contain control characters")
        if len(set(v.strip() for v in self.independent_verifiers)) != len(self.independent_verifiers):
            raise RIError("attestation independent_verifiers must be distinct")
        if (not isinstance(self.assumptions_whitelist, tuple)
                or len(self.assumptions_whitelist) > 64
                or any(not isinstance(a, str) or not 1 <= len(a.strip()) <= 128
                       for a in self.assumptions_whitelist)):
            raise RIError("attestation assumptions_whitelist must be up to 64 non-empty strings")
        if any(ch in a for a in self.assumptions_whitelist for ch in ("\n", "\r", "\x00")):
            raise RIError("attestation assumptions_whitelist must not contain control characters")
        if len(set(a.strip() for a in self.assumptions_whitelist)) != len(self.assumptions_whitelist):
            raise RIError("attestation assumptions_whitelist must be distinct")
        if type(self.semantic_bridge_complete) is not bool:
            raise RIError("attestation semantic_bridge_complete must be a strict bool")
        if not isinstance(self.engineering, EngineeringTier):
            raise RIError("attestation engineering must be an EngineeringTier")
        if not isinstance(self.validity, ValidityTier):
            raise RIError("attestation validity must be a ValidityTier")
        if not isinstance(self.novelty, NoveltyTier):
            raise RIError("attestation novelty must be a NoveltyTier")
        if not isinstance(self.note, str) or len(self.note) > 1024:
            raise RIError("attestation note must be at most 1024 characters")
        # Invariant I7 (anti-conflation & semantic bridge cap):
        # - Incomplete semantic bridge caps validity at <= M2_EXACT_CERTIFIED.
        # - M4_KERNEL_VERIFIED requires FORMAL_KERNEL + semantic_bridge_complete=True.
        # - M2+ requires a deductive/exact verifier (never EMPIRICAL_PROTOCOL alone).
        if not self.semantic_bridge_complete and self.validity in (
            ValidityTier.M3_COMPLETE_PROOF,
            ValidityTier.M4_KERNEL_VERIFIED,
        ):
            raise RIError("incomplete semantic bridge caps validity at M2_EXACT_CERTIFIED")
        if self.validity == ValidityTier.M4_KERNEL_VERIFIED and self.verifier_kind != "FORMAL_KERNEL":
            raise RIError("M4_KERNEL_VERIFIED requires verifier_kind FORMAL_KERNEL")
        if (self.validity in (ValidityTier.M2_EXACT_CERTIFIED, ValidityTier.M3_COMPLETE_PROOF,
                              ValidityTier.M4_KERNEL_VERIFIED)
                and self.verifier_kind == "EMPIRICAL_PROTOCOL"):
            raise RIError("EMPIRICAL_PROTOCOL cannot certify M2+ deductive validity")

    @classmethod
    def parse(cls, value: object) -> VerificationAttestation:
        if isinstance(value, cls):
            return value
        expected_fields = set(cls.__dataclass_fields__)
        if not isinstance(value, dict) or not set(value).issubset(expected_fields):
            raise RIError("attestation fields do not match the contract")
        required_fields = expected_fields - {"note"}
        if not required_fields.issubset(value):
            raise RIError("attestation is missing required fields")
        verifiers_raw = value["independent_verifiers"]
        assumptions_raw = value["assumptions_whitelist"]
        if not isinstance(verifiers_raw, (list, tuple)) or not isinstance(assumptions_raw, (list, tuple)):
            raise RIError("attestation verifier and assumption lists must be sequences")
        try:
            eng = EngineeringTier(value["engineering"])
            val = ValidityTier(value["validity"])
            nov = NoveltyTier(value["novelty"])
        except (ValueError, TypeError) as error:
            raise RIError("invalid attestation tier value") from error
        return cls(
            subject=value["subject"].strip() if isinstance(value["subject"], str) else "",
            artifact_sha256=value["artifact_sha256"] if isinstance(value["artifact_sha256"], str) else "",
            verifier_kind=value["verifier_kind"] if isinstance(value["verifier_kind"], str) else "",
            independent_verifiers=tuple(v.strip() if isinstance(v, str) else v for v in verifiers_raw),
            assumptions_whitelist=tuple(sorted({a.strip() for a in assumptions_raw if isinstance(a, str)}))
            if all(isinstance(a, str) for a in assumptions_raw) else tuple(assumptions_raw),
            semantic_bridge_complete=value["semantic_bridge_complete"],
            engineering=eng,
            validity=val,
            novelty=nov,
            note=value.get("note", ""),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "subject": self.subject.strip(),
            "artifact_sha256": self.artifact_sha256,
            "verifier_kind": self.verifier_kind,
            "independent_verifiers": list(self.independent_verifiers),
            "assumptions_whitelist": sorted(set(self.assumptions_whitelist)),
            "semantic_bridge_complete": self.semantic_bridge_complete,
            "engineering": self.engineering.value,
            "validity": self.validity.value,
            "novelty": self.novelty.value,
            "note": self.note,
        }
