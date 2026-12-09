"""Operator entry points for measuring and reconciling authenticated runs."""
from __future__ import annotations

import math
import hmac
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from . import runner
from .campaign import Campaigns, RunLease
from .contracts import RIError, canonical, digest, from_json
from .execution_contract import environment, environment_id, evaluator_contract
from .receipts import ExecutionReceipt


def execution_identity() -> dict[str, str]:
    snapshot = environment()
    return {**snapshot, "environment": environment_id(snapshot), "contract": evaluator_contract(),
            "runner": digest(Path(runner.__file__).read_bytes()), "driver": digest(runner.DRIVER.encode()),
            "argv": canonical([runner.evaluator_python(), "-I", "-S", "-X", "utf8", "-c", "sha256:" +
                               digest(runner.DRIVER.encode())])}

def execute(campaigns: Campaigns, trial: str, worker: str, key: bytes, evaluator_digest: str,
            *, reproduce: str | None = None, expected_search_generation: int | None = None) -> dict[str, Any]:
    inputs = campaigns.inputs(trial)
    if inputs.hashes["evaluator"] != evaluator_digest:
        raise RIError("explicit trusted evaluator digest does not match the campaign")
    execution = execution_identity()
    observer = None
    if inputs.git_provider is not None:
        from .git_candidate import observe
        from .sandbox import provider_manifest

        execution["sandbox"] = canonical(provider_manifest())
        observer = observe
    lease = campaigns.acquire(trial, worker, execution, key, reproduce=reproduce,
                              expected_search_generation=expected_search_generation)
    start = time.monotonic()
    started_at = time.time()
    path = _journal_path(campaigns, lease.run)
    path.parent.mkdir(exist_ok=True)
    samples = path.with_suffix(".samples")
    samples.mkdir()
    header = {"campaign": inputs.campaign, "trial": trial, "run": lease.run,
              "generation": lease.generation, "token": lease.token, "inputs": inputs.hashes,
              "execution": execution, "started_at": started_at}
    _persist(samples / "header.json", _seal_sample(header, key))
    index = 0

    def checkpoint(seed: int, arm: str, record: dict[str, object]) -> None:
        nonlocal index
        response = record.pop("_candidate_response", None)
        if isinstance(response, bytes):
            record["candidate_response_artifact"] = campaigns.store_candidate_response(lease, key, response)
        event = {"run": lease.run, "index": index, "seed": seed, "arm": arm, "observation": record,
                 "observed_at": time.time(), "elapsed_ms": max(1, math.ceil((time.monotonic() - start) * 1000))}
        _persist(samples / f"{index:03}.json", _seal_sample(event, key))
        index += 1

    runner.measure_campaign(inputs.protocol, inputs.artifacts, campaigns.ledger.path.parent / "scratch",
                            checkpoint=checkpoint, observe=observer)
    _finalize_samples(campaigns, path, lease.run, key)
    return recover(campaigns, lease.run, key)


def _persist(path: Path, content: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
        staging = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            try:
                if os.name == "nt":
                    os.rename(staging, path)
                else:
                    os.link(staging, path)
            except FileExistsError:
                if path.read_bytes() != content:
                    raise RIError("published run journal cannot be replaced") from None
        finally:
            stream.close()
            staging.unlink(missing_ok=True)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _seal_sample(value: object, key: bytes) -> bytes:
    payload = canonical(value)
    mac = hmac.digest(key, b"ri-run-sample-v1\0" + payload.encode(), "sha256").hex()
    return canonical([payload, mac]).encode()


def _open_sample(path: Path, key: bytes) -> dict[str, Any]:
    record = from_json(path.read_bytes())
    if not isinstance(record, list) or len(record) != 2 or any(not isinstance(part, str) for part in record):
        raise RIError("invalid sample checkpoint")
    payload, mac = record
    tag = hmac.digest(key, b"ri-run-sample-v1\0" + payload.encode(), "sha256").hex()
    if not mac.isascii() or not hmac.compare_digest(mac, tag):
        raise RIError("sample checkpoint authentication failed")
    result = from_json(payload)
    if not isinstance(result, dict):
        raise RIError("invalid sample checkpoint payload")
    return result


def recover(campaigns: Campaigns, run: str, key: bytes) -> dict[str, Any]:
    path = _journal_path(campaigns, run)
    if not path.is_file():
        pending = _finalize_samples(campaigns, path, run, key)
        if pending is not None:
            return pending
    record = from_json(path.read_bytes())
    result = campaigns.settle(RunLease(run, record["trial"], record["generation"], record["token"]),
                             record["receipt"].encode(), key)
    return {**result, "receipt_synced_file_mtime": path.stat().st_mtime}


def _finalize_samples(campaigns: Campaigns, path: Path, run: str, key: bytes) -> dict[str, Any] | None:
    directory = path.with_suffix(".samples")
    if not (directory / "header.json").is_file():
        return {"run": run, "disposition": "PENDING_RUN_JOURNAL"}
    header = _open_sample(directory / "header.json", key)
    inputs = campaigns.inputs(header["trial"])
    if header["run"] != run or header["inputs"] != inputs.hashes:
        raise RIError("sample checkpoints belong to a different run or inputs")
    expected = runner.paired_order(inputs.protocol)
    samples: list[dict[str, Any]] = []
    for index, (seed, arm) in enumerate(expected):
        sample = directory / f"{index:03}.json"
        if not sample.exists():
            return {"run": run, "disposition": "PARTIAL_AUTHENTICATED_SAMPLES",
                    "completed_samples": len(samples), "expected_samples": len(expected)}
        event = _open_sample(sample, key)
        if (event["run"], event["index"], event["seed"], event["arm"]) != (run, index, seed, arm):
            raise RIError("sample checkpoint does not match the frozen run schedule")
        samples.append(event)
    observation = from_json(runner.pack_campaign(inputs.protocol, [
        (event["seed"], event["arm"], event["observation"]) for event in samples]))
    last = samples[-1]
    raw = ExecutionReceipt(header["campaign"], header["trial"], run, header["generation"], inputs.hashes,
                           header["execution"], last["elapsed_ms"], observation,
                           {"started_at": header["started_at"], "last_sample_observed_at": last["observed_at"],
                            "measured_samples_ms": float(last["elapsed_ms"])}).seal(key)
    _persist(path, canonical({"trial": header["trial"], "generation": header["generation"],
                             "token": header["token"], "receipt": raw.decode()}).encode())
    return None


def _journal_path(campaigns: Campaigns, run: str) -> Path:
    if len(run) != 64 or any(char not in "0123456789abcdef" for char in run):
        raise RIError("invalid run identity")
    return campaigns.ledger.path.parent / "receipts" / f"{run}.json"
