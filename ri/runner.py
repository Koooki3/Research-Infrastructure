from __future__ import annotations

import base64
import os
import platform
import random
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from .contracts import Decision, Protocol, RIError, canonical, from_json, identity, number
from .process import capture

if TYPE_CHECKING:
    from .ledger import Ledger

# Executed in the child interpreter. Only the operator-supplied evaluator is code.
DRIVER = """
import json, pathlib, runpy
import sys
if sys.stdin.buffer.read(1) != b'1':
    raise SystemExit('supervisor did not authorize evaluation start')
if sys.platform.startswith('linux'):
    import resource
    for name, cap in ((resource.RLIMIT_AS, 512 * 1024**2),
                      (resource.RLIMIT_FSIZE, 2 * 1024**2), (resource.RLIMIT_NOFILE, 64)):
        soft, hard = resource.getrlimit(name)
        limits = [cap] + [limit for limit in (soft, hard) if limit != resource.RLIM_INFINITY]
        cap = min(limits)
        resource.setrlimit(name, (cap, cap))
read = lambda name: json.loads(pathlib.Path(name + '.json').read_bytes())
score = runpy.run_path('evaluator.py')['score']
scores = [[seed, score(read('config'), read('dataset'), seed)] for seed in read('seeds')]
print(json.dumps(scores, allow_nan=False))
"""


def evaluator_python() -> str:
    # The Windows venv launcher creates a second interpreter process. Launch the base
    # executable directly so the Job Object can keep the one-process limit in place.
    return str(getattr(sys, "_base_executable", sys.executable)) if sys.platform == "win32" else sys.executable


def adjudicate(protocol: Protocol, raw: bytes) -> Decision:
    try:
        data = from_json(raw)
        if not isinstance(data, dict) or data.get("outcome") != "ok":
            return Decision.INVALID
        observations = data["scores"]
        if not isinstance(observations, list):
            return Decision.INVALID
        scores: dict[int, tuple[float, float]] = {}
        for item in observations:
            if (not isinstance(item, list) or len(item) != 3 or type(item[0]) is not int
                    or item[0] in scores):
                return Decision.INVALID
            scores[item[0]] = (number(item[1]), number(item[2]))
        return protocol.decide(scores)
    except (ValueError, KeyError, RecursionError):
        return Decision.INVALID


def measure(protocol: Protocol, data: dict[str, bytes], scratch: Path) -> bytes:
    scratch.mkdir(parents=True, exist_ok=True)
    context = {"python": platform.python_version(), "platform": platform.system(),
               "machine": platform.machine()}
    with tempfile.TemporaryDirectory(prefix="attempt-", dir=scratch) as path:
        root = Path(path)
        for name in ("dataset", "baseline", "candidate"):
            from_json(data[name])
        deadline = time.monotonic() + protocol.timeout_seconds
        arms = {arm: _measure_arm(root / arm, protocol, data, arm, deadline)
                for arm in ("baseline", "candidate")}
        outcome = next((str(log["outcome"]) for log, _ in arms.values() if log["outcome"] != "ok"), "ok")
        baseline = arms["baseline"][1]
        candidate = arms["candidate"][1]
        scores = [[seed, baseline[seed], candidate[seed]] for seed in protocol.seeds] if outcome == "ok" else None
        return canonical({"outcome": outcome, "context": context, "scores": scores,
                          "arms": {arm: log for arm, (log, _) in arms.items()}}).encode()


def _measure_arm(root: Path, protocol: Protocol, data: dict[str, bytes], arm: str,
                 deadline: float, output_limit: int = 32_768) -> tuple[dict[str, object], dict[int, float]]:
    root.mkdir()
    (root / "dataset.json").write_bytes(data["dataset"])
    (root / "config.json").write_bytes(data[arm])
    (root / "evaluator.py").write_bytes(data["evaluator"])
    (root / "seeds.json").write_text(canonical(protocol.seeds), encoding="utf-8")
    env = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR") if name in os.environ}
    env.update({name: str(root) for name in ("TEMP", "TMP", "TMPDIR")})
    outcome = "timeout"
    exit_code = None
    streams = {"stdout": b"", "stderr": b""}
    remaining = deadline - time.monotonic()
    if remaining > 0:
        try:
            observed = capture([evaluator_python(), "-I", "-S", "-X", "utf8", "-c", DRIVER],
                               root, env, remaining, output_limit)
        except OSError as error:
            outcome = "error"
            streams["stderr"] = f"{type(error).__name__}: {error}".encode()[:output_limit + 1]
        else:
            exit_code = observed.exit_code
            outcome = observed.stop_reason or ("error" if exit_code else "ok")
            streams = observed.streams
    scores: dict[int, float] = {}
    if outcome == "ok":
        try:
            raw = streams["stdout"]
            if len(raw) > output_limit:
                raise RIError("evaluator output exceeds limit")
            items = from_json(raw)
            if not isinstance(items, list) or len(items) != len(protocol.seeds):
                raise RIError("evaluator must return one result per seed")
            for item, seed in zip(items, protocol.seeds, strict=True):
                if not isinstance(item, list) or len(item) != 2 or type(item[0]) is not int or item[0] != seed:
                    raise RIError("evaluator result does not identify the expected seed")
                scores[seed] = number(item[1])
        except (ValueError, RecursionError):
            outcome = "invalid_output"
    return {"outcome": outcome, "exit_code": exit_code, "streams": {
        name: {"base64": base64.b64encode(raw[:output_limit]).decode(), "truncated": len(raw) > output_limit}
        for name, raw in streams.items()
    }}, scores


def paired_order(protocol: Protocol) -> list[tuple[int, str]]:
    arms = ["baseline", "candidate"]
    schedule = [arms[index % 2] for index in range(len(protocol.seeds))]
    random.Random(int(identity(["balanced-pairs-v1", protocol.seeds]), 16)).shuffle(schedule)
    return [(seed, arm) for seed, first in zip(protocol.seeds, schedule, strict=True)
            for arm in (first, arms[1 - arms.index(first)])]


def measure_campaign(protocol: Protocol, data: dict[str, bytes], scratch: Path, *,
                     checkpoint: Callable[[int, str, dict[str, object]], None] | None = None,
                     observe: Callable[[Path, Protocol, dict[str, bytes], str, float],
                                       tuple[dict[str, object], dict[int, float]]] | None = None) -> bytes:
    """Use separate seed processes, a frozen balanced order and equal arm budgets."""
    from dataclasses import replace

    scratch.mkdir(parents=True, exist_ok=True)
    order = paired_order(protocol)
    # The permit covers startup, evaluation and cleanup. Charge measured overruns rather than
    # truncating them. Leave a portion of the nominal window for supervision and journaling.
    overhead = min(0.25, protocol.timeout_seconds / 10)
    remaining = dict.fromkeys(("baseline", "candidate"), (protocol.timeout_seconds - overhead) / 2)
    records: list[tuple[int, str, dict[str, object]]] = []
    with tempfile.TemporaryDirectory(prefix="paired-", dir=scratch) as path:
        root = Path(path)
        for seed, arm in order:
            start = time.monotonic()
            scoped = replace(protocol, seeds=(seed,))
            if observe is None:
                log, _ = _measure_arm(root / f"{seed}-{arm}", scoped, data, arm, start + remaining[arm], 1024)
            else:
                log, _ = observe(root / f"{seed}-{arm}", scoped, data, arm, start + remaining[arm])
            if checkpoint is not None:
                checkpoint(seed, arm, log)
            remaining[arm] = max(0, remaining[arm] - (time.monotonic() - start))
            records.append((seed, arm, log))
    return pack_campaign(protocol, records)


def pack_campaign(protocol: Protocol, records: list[tuple[int, str, dict[str, object]]]) -> bytes:
    order = paired_order(protocol)
    if [(seed, arm) for seed, arm, _ in records] != order:
        raise RIError("checkpoint does not cover the frozen run schedule")
    logs: dict[str, list[dict[str, object]]] = {arm: [] for arm in ("baseline", "candidate")}
    scores: dict[str, dict[int, float]] = {arm: {} for arm in logs}
    for seed, arm, log in records:
        logs[arm].append({"seed": seed, **log})
        if log["outcome"] == "ok":
            streams = log["streams"]
            if not isinstance(streams, dict):
                raise RIError("checkpoint is missing raw streams")
            values = from_json(base64.b64decode(streams["stdout"]["base64"], validate=True))
            scores[arm][seed] = number(values[0][1])
    arms: dict[str, dict[str, object]] = {}
    for arm, runs in logs.items():
        outcome = next((str(run["outcome"]) for run in runs if run["outcome"] != "ok"), "ok")
        stdout = canonical([[seed, scores[arm][seed]] for seed in protocol.seeds]).encode() if outcome == "ok" else b""
        arms[arm] = {"outcome": outcome, "exit_code": 0 if outcome == "ok" else None, "runs": runs,
                     "streams": {"stdout": {"base64": base64.b64encode(stdout).decode(), "truncated": False},
                                 "stderr": {"base64": "", "truncated": False}}}
    outcome = next((str(log["outcome"]) for log in arms.values() if log["outcome"] != "ok"), "ok")
    pairs = ([[seed, scores["baseline"][seed], scores["candidate"][seed]] for seed in protocol.seeds]
             if outcome == "ok" else None)
    return canonical({"outcome": outcome, "scores": pairs, "arms": arms, "order": order}).encode()


def run(ledger: Ledger, key: str, worker: str, evaluator_digest: str) -> Decision:
    from .contracts import digest

    protocol, data = ledger.inputs(key)
    if digest(data["evaluator"]) != evaluator_digest:
        raise RIError("explicit trusted evaluator digest does not match the frozen evaluator")
    lease = ledger.acquire(key, worker)
    if lease is None:
        raise RIError("trial is active, terminal, or out of budget")
    return ledger.complete(lease, measure(protocol, data, ledger.path.parent / "scratch"))


def demo(ledger: Ledger) -> dict[str, object]:
    from .contracts import digest

    ledger.init("algorithm")
    question = ledger.question("Does the candidate reduce squared loss on a fixed toy dataset?")
    hypothesis = ledger.hypothesis(question, "The candidate lowers loss on every paired seed.",
                                   "Every paired seed has at least one unit worse loss.",
                                   "Seed pairing accounted for the apparent improvement.")
    evaluator = b"""import random
def score(config, dataset, seed):
    bias = random.Random(seed).choice(dataset['biases'])
    return (config['prediction'] + bias - dataset['target']) ** 2
"""
    profile = Protocol((7, 11, 13), "min", 1, -1, 2, 10, 5)
    key = ledger.freeze(hypothesis, profile, evaluator=evaluator,
                        dataset=b'{"biases":[-1,0,1],"target":10}',
                        baseline=b'{"prediction":3}', candidate=b'{"prediction":9}')
    report = ledger.evidence(key)
    if report["result"] is None:
        run(ledger, key, "ri-demo", digest(evaluator))
        report = ledger.evidence(key)
    return report
