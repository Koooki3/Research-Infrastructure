"""Operator entry points for measuring and reconciling authenticated runs."""
from __future__ import annotations

import math
import os
import time
from pathlib import Path
from typing import Any

from . import runner
from .campaign import Campaigns, RunLease
from .contracts import RIError, canonical, digest, from_json
from .execution_contract import environment, environment_id, evaluator_contract
from .receipts import ExecutionReceipt


def execution_identity() -> dict[str, str]:
    return {**environment(), "environment": environment_id(), "contract": evaluator_contract(),
            "runner": digest(Path(runner.__file__).read_bytes()), "driver": digest(runner.DRIVER.encode()),
            "argv": canonical([runner.evaluator_python(), "-I", "-S", "-X", "utf8", "-c", "sha256:" +
                               digest(runner.DRIVER.encode())])}

def execute(campaigns: Campaigns, trial: str, worker: str, key: bytes, evaluator_digest: str,
            *, reproduce: str | None = None) -> dict[str, Any]:
    inputs = campaigns.inputs(trial)
    if inputs.hashes["evaluator"] != evaluator_digest:
        raise RIError("explicit trusted evaluator digest does not match the campaign")
    execution = execution_identity()
    lease = campaigns.acquire(trial, worker, execution, key, reproduce=reproduce)
    start = time.monotonic()
    observation = from_json(runner.measure_campaign(inputs.protocol, inputs.artifacts,
                                                    campaigns.ledger.path.parent / "scratch"))
    elapsed = max(1, math.ceil((time.monotonic() - start) * 1000))
    raw = ExecutionReceipt(inputs.campaign, trial, lease.run, lease.generation, inputs.hashes,
                           execution, elapsed, observation).seal(key)
    receipt_path = _journal_path(campaigns, lease.run)
    receipt_path.parent.mkdir(exist_ok=True)
    staging = receipt_path.with_suffix(".tmp")
    with staging.open("xb") as stream:
        stream.write(canonical({"trial": trial, "generation": lease.generation, "token": lease.token,
                                "receipt": raw.decode()}).encode())
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(staging, receipt_path)
    return recover(campaigns, lease.run, key)


def recover(campaigns: Campaigns, run: str, key: bytes) -> dict[str, Any]:
    path = _journal_path(campaigns, run)
    record = from_json(path.read_bytes())
    return campaigns.settle(RunLease(run, record["trial"], record["generation"], record["token"]),
                            record["receipt"].encode(), key)


def _journal_path(campaigns: Campaigns, run: str) -> Path:
    if len(run) != 64 or any(char not in "0123456789abcdef" for char in run):
        raise RIError("invalid run identity")
    return campaigns.ledger.path.parent / "receipts" / f"{run}.json"
