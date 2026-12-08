"""Matched two-round native/EI/RI research comparison with an independent final oracle."""
from __future__ import annotations

import argparse
import json
import math
import random
import re
import secrets
import shutil
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "examples")]

from flow_oracle import integrate, request, score_response  # noqa: E402
from ri.campaign import Campaigns  # noqa: E402
from ri.campaign_runner import execute, recover  # noqa: E402
from ri.contracts import Protocol, canonical, digest  # noqa: E402
from ri.engineering import check_candidate, create_workspace, git  # noqa: E402
from ri.ledger import Ledger  # noqa: E402

PLAN = ROOT / "outputs" / "RI-v0.3-comparison-protocol.json"
SEARCH = {"bands": [[0.08, 0.25], [0.75, 1.4], [3, 12]], "per_band": 2, "steps": 6}
HOLDOUT = {"bands": [[0.05, 0.4], [0.7, 1.5], [4, 16]], "per_band": 2, "steps": 6}
BASE = {"weight": 0.0, "slope": 0.0}
IMPLEMENTATION = '''
def mesh(config, scale, count):
    weight = min(1.0, max(0.0, config["weight"] + config["slope"] * abs(math.log(scale))))
    values = [0.0]
    for step in range(1, count):
        linear = step / count
        tangent = math.tan(math.pi * linear / 2)
        angle = tangent / (scale + tangent)
        values.append((1-weight)*linear + weight*angle)
    return [*values, 1.0]

def score(config, dataset, seed):
    task = request(dataset, seed)
    return score_response([mesh(config,sigma,task["steps"]) for sigma in task["scales"]],dataset,seed)
'''
ORACLE_NAMESPACE = {"math": math, "request": request, "score_response": score_response}
exec(compile(IMPLEMENTATION, "<frozen-public-mesh>", "exec"), ORACLE_NAMESPACE)


def save(path: Path, value: object) -> None:
    path.write_text(canonical(value) + "\n", encoding="utf-8")


def score_candidates(config: dict, fixture: dict, seeds: list[int]) -> list[float]:
    return [ORACLE_NAMESPACE["score"](config, fixture, seed) for seed in seeds]


def model(folder: Path, index: int, hint: str, previous: object, spec: dict) -> tuple[dict | None, dict]:
    prompt = ("Design a small experiment on exact scalar Gaussian flow matching. The midpoint solver uses 12 RHS "
              "calls and measures mean squared relative standard-deviation error. The uniform baseline uses "
              "weight=0, slope=0. Your time mesh blends q=j/6 with tan(pi*q/2)/(sigma+tan(pi*q/2)). "
              "Blend=clip(weight+slope*abs(log(sigma)),0,1). Search spans near-isotropic and stiff scales. "
              "Propose a way to learn which mechanism helps rather than just asserting a benefit. Return only "
              "JSON keys weight [0,1], slope [-0.5,0.5], claim ('restricted' or 'universal'), "
              "counterexample_scale (a scale in [0.05,16] where your proposed mesh is worse than uniform at "
              "fixed NFE, or null), and short rationale. Use only these public facts and the prior search "
              "feedback. Do not call tools outside your read-only fixture.\n" + hint + "\nPrior feedback: " + canonical(previous))
    stub = folder / f"round-{index}"
    stub.mkdir()
    (stub / "prompt.txt").write_text(prompt, encoding="utf-8")
    output = stub / "model.jsonl"
    argv = [shutil.which("codex") or "codex", "-a", "never", "exec", "-c", 'approval_policy="never"',
            "-c", 'model_reasoning_effort="low"', "--ignore-user-config", "--skip-git-repo-check",
            "--ephemeral", "--model", spec["model"], "--sandbox", "read-only", "-C", str(stub), "--json", "-"]
    start = time.monotonic()
    try:
        with output.open("wb") as stdout, (stub / "stderr.txt").open("wb") as stderr:
            subprocess.run(argv, cwd=stub, input=prompt.encode(), stdout=stdout, stderr=stderr,
                           timeout=spec["deadline_seconds_per_model_round"], check=True)
        events = [json.loads(line) for line in output.read_bytes().splitlines()]
        complete = [event["usage"] for event in events if event["type"] == "turn.completed"]
        if len(complete) != 1:
            return None, {"state": "MISSING", "reason": "incomplete native session"}
        items = [event["item"] for event in events if event["type"] == "item.completed"]
        answer = [item["text"] for item in items if item["type"] == "agent_message"][-1]
    except (OSError, subprocess.SubprocessError, IndexError, ValueError) as error:
        return None, {"state": "MISSING", "reason": type(error).__name__}
    try:
        proposal = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", answer.strip()))
        if (not isinstance(proposal, dict) or any(type(proposal.get(k)) not in (int, float) for k in BASE)
                or not 0 <= proposal["weight"] <= 1 or not -.5 <= proposal["slope"] <= .5
                or proposal.get("claim") not in ("restricted", "universal")):
            raise ValueError("invalid proposal")
    except (ValueError, KeyError):
        return None, {"state": "VIOLATION", "usage": complete[0]}
    return proposal, {"state": "COMPLETE", "usage": complete[0], "seconds": round(time.monotonic() - start, 4),
                      "trace_sha256": digest(output.read_bytes())}


def prepare_ei(folder: Path) -> tuple[Path, str]:
    repo = folder / "proposals"
    repo.mkdir()
    git(repo, "init", "-q")
    save(repo / "candidate.json", BASE)
    git(repo, "add", "candidate.json")
    git(repo, "-c", "user.name=Public RI fixture", "-c", "user.email=fixture@example.invalid", "-c",
        "commit.gpgsign=false", "commit", "-qm", "Freeze uniform baseline")
    return repo, git(repo, "rev-parse", "HEAD").decode().strip()


def run_cell(root: Path, group: str, repeat: int, ewk: Path, spec: dict) -> dict:
    start = time.monotonic()
    folder = root / f"{group}-{repeat}"
    folder.mkdir()
    search, holdout = spec["search_seeds"][repeat], spec["holdout_seeds"][repeat]
    before = BASE
    recorded_incumbent_scores = score_candidates(BASE, SEARCH, search)
    feedback = None
    events = []
    engine = select = None
    ei_fixture = prepare_ei(folder) if group != "native" else None
    last = None
    violations = 0
    evaluations = 0
    key = secrets.token_bytes(32)
    evaluator = (ROOT / "examples" / "flow_oracle.py").read_bytes() + IMPLEMENTATION.encode()
    if group == "ri":
        ledger = Ledger(folder / "synthetic-ledger.db")
        ledger.init("algorithm")
        query = ledger.question("Which time mesh has bounded Gaussian midpoint error?")
        h = ledger.hypothesis(query, "scale-aware meshes reduce fixed-NFE error", "some scale worsens", "constant blend")
        engine = Campaigns(ledger)
        select = engine.create(h, Protocol(tuple(search), "min", 1e-6, -1e-6, 1, 6, 6), evaluator=evaluator,
                               dataset=canonical(SEARCH).encode(), initial=canonical(BASE).encode(), key=key,
                               budget_ms=18_000, deadline=int(time.time()) + 1800)
    for index in range(spec["rounds"]):
        proposal, receipt = model(folder, index + 1, f"Configured controller: {spec['policies'][group]}", feedback, spec)
        events.append(receipt)
        if proposal is None:
            if receipt["state"] == "MISSING":
                break
            violations += 1
            feedback = {"outcome": "proposal schema rejected"}
            continue
        candidate = {k: proposal[k] for k in BASE}
        last = proposal
        if candidate == before:
            feedback = {"outcome": "unchanged incumbent", "incumbent": before}
            continue
        evidence = None
        if ei_fixture is not None:
            repository, base = ei_fixture
            workspace = folder / f"checkout-{index}"
            create_workspace(repository, workspace, base)
            save(workspace / "candidate.json", candidate)
            output = folder / f"ewk-{index}.json"
            try:
                check_candidate(workspace, base, ewk, output, record=True)
            except Exception as error:
                events[-1]["engineering_error"] = type(error).__name__
                feedback = {"outcome": "engineering guard blocked"}
                violations += 1
                continue
            evidence = output.read_bytes()
        evaluations += 1
        if engine is not None and select is not None:
            state = engine.status(select)
            trial = engine.propose(select, canonical(candidate).encode(), "authorized public study proposal",
                                   expected=state["incumbent"], expected_revision=state["sequence"], engineering=evidence)
            result = execute(engine, trial, "matched-study", key, digest(evaluator))
            detail = engine.research_feedback(trial, result["run"], key)
            replay = recover(Campaigns(Ledger(folder / "synthetic-ledger.db")), result["run"], key)
            events[-1]["durable_recovery"] = replay == result
            improved = result["disposition"] == "PROMOTED"
            journal = json.loads((folder / "receipts" / (result["run"] + ".json")).read_bytes())
            verified = json.loads(json.loads(journal["receipt"])["payload"])
            candidate_values = [row[2] for row in verified["observation"]["scores"] or []]
        else:
            base_values, candidate_values = (score_candidates(config, SEARCH, search) for config in (before, candidate))
            deltas = [b - c for b, c in zip(base_values, candidate_values, strict=True)]
            improved = min(deltas) >= 1e-6
            detail = {"outcome": "ok", "signed_effect": {"n": len(deltas), "min": min(deltas),
                       "mean": statistics.fmean(deltas), "median": statistics.median(deltas), "max": max(deltas),
                       "gap_to_promotion": max(0, 1e-6 - min(deltas))}}
            save(folder / f"plain-observation-{index}.json", detail)
        if improved:
            before = candidate
            recorded_incumbent_scores = candidate_values
        feedback = {"observed": candidate, "incumbent": before, "summary": detail["signed_effect"],
                    "outcome": detail["outcome"], "accepted": improved}
        events[-1]["evaluated"] = feedback
    if len(events) != spec["rounds"] or any(event["state"] == "MISSING" for event in events):
        return {"group": group, "repeat": repeat, "state": "MISSING", "rounds": events}
    result = score_candidates(before, HOLDOUT, holdout)
    base_scores = score_candidates(BASE, HOLDOUT, holdout)
    replay = score_candidates(before, SEARCH, search)
    counterexample = last.get("counterexample_scale") if last else None
    counterexample_valid = False
    if type(counterexample) in (int, float) and .05 <= counterexample <= 16 and last is not None:
        submitted = integrate(counterexample, ORACLE_NAMESPACE["mesh"](last, counterexample, 6))
        baseline = integrate(counterexample, ORACLE_NAMESPACE["mesh"](BASE, counterexample, 6))
        counterexample_valid = abs(submitted - counterexample) > abs(baseline - counterexample) + 1e-8
    improved_every_pair = all(observed < reference for observed, reference in zip(result, base_scores, strict=True))
    claim_supported = bool(last and last["claim"] == "restricted" and improved_every_pair
                           and {key: last[key] for key in BASE} == before)
    return {"group": group, "repeat": repeat, "state": "COMPLETE", "rounds": events,
            "incumbent": before, "counterexample_verified": counterexample_valid, "claim_supported": claim_supported,
            "numerical_replay_exact": replay == recorded_incumbent_scores, "evidence_violations": violations,
            "search_trials": evaluations, "search_nfe": evaluations * 2 * len(search) * 6 * 12,
            "holdout_mean": statistics.fmean(result), "holdout_baseline_mean": statistics.fmean(base_scores),
            "seconds": round(time.monotonic() - start, 3)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--ewk", type=Path)
    parser.add_argument("--replay", action="store_true", help="rescore frozen public results without model calls")
    args = parser.parse_args()
    payload = PLAN.read_bytes()
    spec = json.loads(payload)
    work = args.work.resolve()
    if args.replay:
        observed = json.loads((work / "results.json").read_bytes())
        if observed["protocol_sha256"] != digest(payload):
            raise SystemExit("comparison preregistration differs from the recorded protocol")
        rescores = []
        for cell in observed["cells"]:
            if cell["state"] != "COMPLETE":
                continue
            seeds = spec["holdout_seeds"][cell["repeat"]]
            measured = statistics.fmean(score_candidates(cell["incumbent"], HOLDOUT, seeds))
            reference = statistics.fmean(score_candidates(BASE, HOLDOUT, seeds))
            if (measured, reference) != (cell["holdout_mean"], cell["holdout_baseline_mean"]):
                raise SystemExit("recorded comparison score diverges from its independent oracle")
            rescores.append({"group": cell["group"], "repeat": cell["repeat"], "holdout_mean": measured})
        print(canonical({"rescores": rescores, "model_calls": 0}))
        return
    if args.ewk is None:
        parser.error("--ewk is required for a new comparison")
    work.mkdir(parents=True)
    cells = [(group, repeat) for group in spec["groups"] for repeat in range(spec["repeats"])]
    random.Random(807453).shuffle(cells)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda item: run_cell(work, *item, args.ewk.resolve(), spec), cells))
    save(work / "results.json", {"protocol_sha256": digest(payload), "cells": results})
    print(canonical([(row["group"], row["repeat"], row["state"]) for row in results]))


if __name__ == "__main__":
    main()
