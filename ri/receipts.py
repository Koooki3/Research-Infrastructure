"""Authenticated receipts for the operator-controlled execution path."""
from __future__ import annotations

import base64
import binascii
import hmac
from dataclasses import dataclass, asdict
from typing import Any

from .contracts import Decision, Protocol, RIError, canonical, digest, from_json, identity, number


@dataclass(frozen=True)
class ExecutionReceipt:
    campaign: str
    trial: str
    run: str
    generation: int
    inputs: dict[str, str]
    execution: dict[str, str]
    elapsed_ms: int
    observation: dict[str, Any]
    timing: dict[str, float] | None = None

    def seal(self, key: bytes) -> bytes:
        validate_key(key)
        payload = canonical(asdict(self))
        signature = hmac.digest(key, ("ri-execution-v1\0" + payload).encode(), "sha256").hex()
        return canonical({"payload": payload, "tag": signature, "version": 1}).encode()


def validate_key(key: bytes) -> str:
    if len(key) != 32:
        raise RIError("trusted execution key must be exactly 32 random bytes")
    return digest(key)


def open_receipt(raw: bytes, key: bytes, fingerprint: str) -> dict[str, Any]:
    if not hmac.compare_digest(validate_key(key), fingerprint):
        raise RIError("execution key does not match the campaign authority")
    envelope = from_json(raw)
    if (not isinstance(envelope, dict) or set(envelope) != {"payload", "tag", "version"}
            or type(envelope["version"]) is not int or envelope["version"] != 1
            or not isinstance(envelope["payload"], str) or not isinstance(envelope["tag"], str)
            or not envelope["tag"].isascii()):
        raise RIError("execution receipt envelope is invalid")
    expected = hmac.digest(key, ("ri-execution-v1\0" + envelope["payload"]).encode(), "sha256").hex()
    if not hmac.compare_digest(expected, envelope["tag"]):
        raise RIError("execution receipt authentication failed")
    content = from_json(envelope["payload"])
    fields = set(ExecutionReceipt.__dataclass_fields__)
    if not isinstance(content, dict) or set(content) not in (fields, fields - {"timing"}):
        raise RIError("execution receipt fields do not match the contract")
    return content


def run_identity(trial: str, generation: int, execution: dict[str, str], nonce: str) -> str:
    return identity(["run-v2", trial, generation, execution, nonce])


def verified_decision(protocol: Protocol, observation: object) -> Decision:
    """Derive scores from authenticated raw stdout and reject inconsistent summaries."""
    from .runner import paired_order

    if not isinstance(observation, dict):
        raise RIError("observation must be an object")
    if observation.get("order") != [list(item) for item in paired_order(protocol)]:
        raise RIError("observation does not follow the frozen balanced seed order")
    arms = observation.get("arms")
    if not isinstance(arms, dict) or set(arms) != {"baseline", "candidate"}:
        raise RIError("observation is missing raw arm evidence")
    outcomes: list[str] = []
    scores: list[list[float]] = []
    for arm in ("baseline", "candidate"):
        record = arms[arm]
        if not isinstance(record, dict) or not isinstance(record.get("streams"), dict):
            raise RIError("arm is missing raw streams")
        outcome = record.get("outcome")
        if outcome not in ("ok", "timeout", "error", "invalid_output", "output_limit"):
            raise RIError("invalid evaluator outcome")
        executions = record.get("runs")
        if not isinstance(executions, list) or len(executions) != len(protocol.seeds):
            raise RIError("missing per-seed execution evidence")
        details: list[float] = []
        seed_outcomes = []
        for expected_seed, execution in zip(protocol.seeds, executions, strict=True):
            if (not isinstance(execution, dict) or type(execution.get("seed")) is not int
                    or execution["seed"] != expected_seed):
                raise RIError("per-seed execution does not match the frozen protocol")
            streams = execution.get("streams")
            if not isinstance(streams, dict) or set(streams) != {"stdout", "stderr"}:
                raise RIError("per-seed raw streams are incomplete")
            captured = _decode_stream(streams["stdout"], 1024)
            _decode_stream(streams["stderr"], 1024)
            per_seed = execution.get("outcome")
            if per_seed not in ("ok", "timeout", "error", "invalid_output", "output_limit"):
                raise RIError("invalid per-seed execution outcome")
            seed_outcomes.append(per_seed)
            if per_seed == "ok":
                if type(execution.get("exit_code")) is not int or execution["exit_code"] != 0 or captured[1]:
                    raise RIError("per-seed process status disagrees with output")
                values = from_json(captured[0])
                if not isinstance(values, list) or len(values) != 1:
                    raise RIError("per-seed output must contain exactly one observation")
                details.append(_score(values[0], expected_seed))
        if outcome != next((state for state in seed_outcomes if state != "ok"), "ok"):
            raise RIError("aggregate outcome disagrees with per-seed execution")
        outcomes.append(outcome)
        streams = record["streams"]
        if set(streams) != {"stdout", "stderr"}:
            raise RIError("arm streams do not match the contract")
        raw = {name: _decode_stream(streams[name]) for name in ("stdout", "stderr")}
        if outcome == "ok":
            if type(record.get("exit_code")) is not int or record["exit_code"] != 0 or raw["stdout"][1]:
                raise RIError("successful arm has incompatible process status or output")
            values = from_json(raw["stdout"][0])
            if not isinstance(values, list) or len(values) != len(protocol.seeds):
                raise RIError("raw scores do not cover the frozen seeds")
            arm_scores = [_score(pair, seed) for pair, seed in zip(values, protocol.seeds, strict=True)]
            if arm_scores != details:
                raise RIError("aggregate scores disagree with raw per-seed output")
            scores.append(details)
    outcome = next((state for state in outcomes if state != "ok"), "ok")
    if observation.get("outcome") != outcome:
        raise RIError("reported outcome disagrees with raw arms")
    if outcome != "ok":
        if observation.get("scores") is not None:
            raise RIError("failed execution cannot declare scores")
        return Decision.INVALID
    expected = [[seed, left, right] for seed, left, right in zip(protocol.seeds, *scores, strict=True)]
    reported = observation.get("scores")
    if not isinstance(reported, list) or len(reported) != len(expected):
        raise RIError("reported scores disagree with raw arms")
    for pair, reference in zip(reported, expected, strict=True):
        if (not isinstance(pair, list) or len(pair) != 3 or type(pair[0]) is not int
                or pair[0] != reference[0] or [number(value) for value in pair[1:]] != reference[1:]):
            raise RIError("reported scores disagree with raw arms")
    return protocol.decide({int(seed): (left, right) for seed, left, right in expected})


def _score(pair: object, seed: int) -> float:
    if not isinstance(pair, list) or len(pair) != 2 or type(pair[0]) is not int or pair[0] != seed:
        raise RIError("raw score does not match the frozen seed")
    return number(pair[1])


def _decode_stream(record: object, limit: int = 32_768) -> tuple[bytes, bool]:
    if (not isinstance(record, dict) or set(record) != {"base64", "truncated"}
            or not isinstance(record["base64"], str) or type(record["truncated"]) is not bool):
        raise RIError("malformed raw stream")
    try:
        content = base64.b64decode(record["base64"], validate=True)
    except (binascii.Error, ValueError) as error:
        raise RIError("malformed raw stream bytes") from error
    if len(content) > limit:
        raise RIError("raw stream exceeds capture limit")
    return content, record["truncated"]
