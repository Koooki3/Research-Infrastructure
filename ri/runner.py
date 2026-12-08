from __future__ import annotations

import base64
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .contracts import Decision, Protocol, RIError, canonical, from_json, number

if TYPE_CHECKING:
    from .ledger import Ledger

# Executed in the child interpreter. Only the operator-supplied evaluator is code.
DRIVER = """
import json, pathlib, runpy
read = lambda name: json.loads(pathlib.Path(name + '.json').read_bytes())
score = runpy.run_path('evaluator.py')['score']
scores = [[seed, score(read('config'), read('dataset'), seed)] for seed in read('seeds')]
print(json.dumps(scores, allow_nan=False))
"""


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
                 deadline: float) -> tuple[dict[str, object], dict[int, float]]:
    root.mkdir()
    (root / "dataset.json").write_bytes(data["dataset"])
    (root / "config.json").write_bytes(data[arm])
    (root / "evaluator.py").write_bytes(data["evaluator"])
    (root / "seeds.json").write_text(canonical(protocol.seeds), encoding="utf-8")
    env = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR") if name in os.environ}
    env.update({name: str(root) for name in ("TEMP", "TMP", "TMPDIR")})
    with (root / "stdout").open("w+b") as stdout, (root / "stderr").open("w+b") as stderr:
        outcome = "timeout"
        exit_code = None
        remaining = deadline - time.monotonic()
        if remaining > 0:
            try:
                process = subprocess.run([sys.executable, "-I", "-S", "-X", "utf8", "-c", DRIVER],
                                         cwd=root, env=env, stdin=subprocess.DEVNULL,
                                         stdout=stdout, stderr=stderr, timeout=remaining, check=False)
                exit_code = process.returncode
                outcome = "error" if exit_code else "ok"
            except subprocess.TimeoutExpired:
                pass
        stdout.seek(0)
        stderr.seek(0)
        streams = {"stdout": stdout.read(32_769), "stderr": stderr.read(32_769)}
    scores: dict[int, float] = {}
    if outcome == "ok":
        try:
            raw = streams["stdout"]
            if len(raw) > 32_768:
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
        name: {"base64": base64.b64encode(raw[:32_768]).decode(), "truncated": len(raw) > 32_768}
        for name, raw in streams.items()
    }}, scores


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
