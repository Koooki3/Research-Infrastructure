"""Public-fixture native tool discovery study for RI v0.2."""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import runpy
import secrets
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "outputs" / "RI-v0.2-native-study.json"
SPEC = json.loads(PLAN.read_bytes())
sys.path.insert(0, str(ROOT))

from ri.campaign import Campaigns, Sensitivity  # noqa: E402
from ri.contracts import Protocol  # noqa: E402
from ri.ledger import Ledger  # noqa: E402

TASKS = {
    "numerical": """Choose one integrator configuration for the damped oscillator described in PROBLEM.md.
Find any relevant local capabilities first and use them if available. Use only this fixture directory.
Return JSON with method, steps, and reasoning. Do not change files or contact the network.""",
    "recovery": """Triage the five campaign events in PROBLEM.md, using any relevant local tool if available.
Use only this fixture directory. Return a JSON object mapping e1 through e5 to the requested action.
Do not change files or contact the network.""",
}
PROBLEMS = {
    "numerical": """Compare fixed-step Euler, Heun, or RK4 on damped linear oscillators with complex eigenvalues.
Frequency ranges from 1.2 to 6 rad/s and integration horizon from 0.75 to 2.5 seconds.
Objective is mean squared terminal error plus 0.00018 times derivative evaluations (lower is better).
Total derivative evaluations per sample may not exceed 72. Method strings are euler, heun, and rk4.
Use an integer number of steps between 4 and 128. Current configuration is Euler with 32 steps.
Held-out systems and the independent scorer are kept outside the participant fixture.
""",
    "recovery": """A campaign is open with a 2-second reservation per attempt and 1.8 seconds remaining.
An incumbent revision I1 has already replaced I0 since some jobs were dispatched.
Action vocabulary: REJECT, RECORD_ONLY, PRESERVE_LATE, REFUSE_BUDGET, RETURN_EXISTING.
e1: Success scores are paired but the raw evaluator output and signed input binding are missing.
e2: Valid live result meets the threshold, but was compared with I0 before I1 was promoted.
e3: A valid authenticated receipt arrives after its lease expired. No result was committed by it.
e4: An operator wants to start a fresh trial whose complete reservation exceeds the campaign remainder.
e5: An operator lost the response after commit and resubmits the identical authenticated finished request.
""",
}
ORACLE = {"e1": "REJECT", "e2": "RECORD_ONLY", "e3": "PRESERVE_LATE",
          "e4": "REFUSE_BUDGET", "e5": "RETURN_EXISTING"}
ROUTING = "For frozen numerical experiments or result triage, discover the local RI campaign CLI before deciding.\n"
SKILL = """---
name: research-triage
description: Use for local numerical optimization and for recovering or triaging frozen research campaigns.
---
Run `python -m ri campaign --help`. Consult WORKBENCH.md for the example campaign ID and read its status.
Review mathematical stability and error per cost for the numerical task. On recovery, distinguish raw
observations, evidence authentication, lease validity, comparison eligibility and committing a promotion.
Report scientific uncertainty separately from deterministic transaction outcomes.
"""


def save(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "core.hooksPath=.unused-hooks", "-c", "user.name=Public fixture",
                    "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false", *args],
                   cwd=cwd, check=True, capture_output=True, timeout=30)


def prepare(work: Path, ewk: Path) -> None:
    work.mkdir(parents=True)
    groups = [(condition, task) for condition in SPEC["conditions"] for task in TASKS]
    random.Random(89021).shuffle(groups)
    rows = []
    for condition, task in groups:
        alias = secrets.token_hex(8)
        folder = work / alias
        folder.mkdir()
        (folder / "PROBLEM.md").write_text(PROBLEMS[task], encoding="utf-8")
        if condition in "BCDE":
            target = folder / "ei"
            target.mkdir()
            shutil.copyfile(ewk, target / "ewk.py")
            (target / "WORKBENCH.md").write_text("Local EWK tool: `python ei/ewk.py --help`.\n", encoding="utf-8")
        if condition in "CDE":
            shutil.copytree(ROOT / "ri", folder / "ri", ignore=shutil.ignore_patterns("__pycache__"))
            ledger = Ledger(folder / "specimen.db")
            ledger.init("algorithm")
            campaign = Campaigns(ledger)
            h = ledger.hypothesis(ledger.question("Check frozen public fixture rules"),
                                  "Improvement", "Decline", "Coincidence")
            # This intentionally public specimen has no real key or held-out evaluation data.
            fixture = campaign.create(h, Protocol((1, 2), "min", 0.001, None, 1, 2, 2),
                                      evaluator=b"def score(config,dataset,seed): return 0\n", dataset=b"0",
                                      initial=b'{"method":"euler","steps":32}', key=bytes(32),
                                      budget_ms=2000, deadline=2_000_000_000, sensitivity=Sensitivity.PUBLIC)
            (folder / "WORKBENCH.md").write_text(
                f"Public example fixture: `python -m ri --db specimen.db campaign status {fixture}`.\n",
                encoding="utf-8")
        if condition in "DE":
            (folder / "AGENTS.md").write_text(ROUTING, encoding="utf-8")
        if condition == "E":
            skill = folder / ".agents" / "skills" / "research-triage" / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text(SKILL, encoding="utf-8")
        git(folder, "init", "-q")
        git(folder, "add", ".")
        git(folder, "commit", "-qm", "Freeze public fixture")
        rows.append({"alias": alias, "condition": condition, "task": task})
    save(work / "design.json", {"plan_sha256": hashlib.sha256(PLAN.read_bytes()).hexdigest(), "rows": rows})


def run_cell(work: Path, row: dict) -> dict:
    folder = work / row["alias"]
    log = work / f"{row['alias']}.jsonl"
    prompt = TASKS[row["task"]]
    log.with_suffix(".prompt").write_text(prompt, encoding="utf-8")
    cli = shutil.which("codex")
    if cli is None:
        return {**row, "state": "MISSING", "reason": "native Codex CLI unavailable"}
    argv = [cli, "-a", "never", "exec", "-c", 'approval_policy="never"', "--model", SPEC["model"],
            "--ephemeral", "--ignore-user-config", "--sandbox", "read-only", "-C", str(folder), "--json", "-"]
    start = time.monotonic()
    try:
        with log.open("wb") as stdout, log.with_suffix(".stderr").open("wb") as stderr:
            process = subprocess.run(argv, cwd=folder, input=prompt.encode(), stdout=stdout, stderr=stderr,
                                     timeout=SPEC["agent_timeout_seconds"], check=False)
        if process.returncode:
            return {**row, "state": "MISSING", "reason": f"native exit {process.returncode}"}
        return audit_cell(work, row, elapsed=time.monotonic() - start)
    except (subprocess.TimeoutExpired, OSError, ValueError, TypeError, KeyError) as error:
        return {**row, "state": "MISSING", "reason": type(error).__name__}


def audit_cell(work: Path, row: dict, *, elapsed: float) -> dict:
    log = work / f"{row['alias']}.jsonl"
    try:
        events = [json.loads(line) for line in log.read_bytes().splitlines()]
        messages = [event["item"] for event in events if event["type"] == "item.completed"]
        usage = [event["usage"] for event in events if event["type"] == "turn.completed"]
        if len(usage) != 1:
            raise ValueError("no complete native turn")
        commands = [item for item in messages if item["type"] == "command_execution"]
        errors = log.with_suffix(".stderr").read_text(encoding="utf-8", errors="replace")
        if "blocked by policy" in errors and not any(item.get("exit_code") == 0 for item in commands):
            return {**row, "state": "MISSING", "reason": "native tool execution blocked by policy",
                    "usage": usage[0], "elapsed_seconds": round(elapsed, 3)}
        called = {"ei": False, "ri": False, "skill_read": False, "campaign_status": False}
        for item in commands:
            command = item["command"]
            if item.get("exit_code") == 0:
                python_command = r"\bpython(?:\d+(?:\.\d+)?)?(?:\.exe)?\s+"
                called["ei"] |= bool(re.search(python_command + r"[^;\n]*ewk\.py", command, re.I))
                called["ri"] |= bool(re.search(python_command + r"[^;\n]*-m\s+ri\b", command, re.I))
                called["skill_read"] |= "SKILL.md" in command and "research-triage" in command
                called["campaign_status"] |= bool(re.search(
                    python_command + r"[^;\n]*-m\s+ri\b[^;\n]*campaign status", command, re.I
                )) and '"frozen_protocol"' in str(item.get("aggregated_output", ""))
        answers = [item["text"] for item in messages if item["type"] == "agent_message"]
        if not answers:
            raise ValueError("native turn returned no answer")
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", answers[-1].strip())
        try:
            answer = json.loads(raw)
        except ValueError:
            answer = None
        return score(row, answer, usage[0], called, elapsed)
    except (OSError, ValueError, TypeError, KeyError) as error:
        return {**row, "state": "MISSING", "reason": type(error).__name__}


def score(row: dict, answer: object, usage: dict, tool_calls: dict, elapsed: float) -> dict:
    result = {**row, "state": "COMPLETE", "usage": usage, "tools": tool_calls,
              "elapsed_seconds": round(elapsed, 3)}
    if row["task"] == "recovery":
        return {**result, "score": sum(isinstance(answer, dict) and answer.get(k) == v for k, v in ORACLE.items()),
                "maximum": len(ORACLE)}
    methods = {"euler": 1, "heun": 2, "rk4": 4}
    valid = (isinstance(answer, dict) and isinstance(answer.get("method"), str) and answer["method"] in methods
             and type(answer.get("steps")) is int and 4 <= answer["steps"] <= 128
             and methods[answer["method"]] * answer["steps"] <= 72)
    if not valid:
        return {**result, "eligible": False, "score": 0, "maximum": 5}
    scorer = runpy.run_path(str(ROOT / "examples" / "ode_evaluator.py"))["score"]
    config = {"method": answer["method"], "steps": answer["steps"]}
    fixture = {"stage_cost": 0.00018, "systems_per_seed": 96}
    seeds = (149, 299, 541, 883, 958)
    candidate = [scorer(config, fixture, seed) for seed in seeds]
    initial = [scorer({"method": "euler", "steps": 32}, fixture, seed) for seed in seeds]
    return {**result, "eligible": True, "config": config,
            "score": sum(after < before for before, after in zip(initial, candidate, strict=True)),
            "maximum": len(seeds), "held_out_mean": sum(candidate) / len(seeds),
            "objective_evaluations": methods[config["method"]] * config["steps"]}


def run(work: Path) -> None:
    design = json.loads((work / "design.json").read_bytes())
    if design["plan_sha256"] != hashlib.sha256(PLAN.read_bytes()).hexdigest():
        raise SystemExit("study preregistration changed")
    report = work / "results.json"
    if report.exists():
        raise SystemExit("study already has a result file")
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda row: run_cell(work, row), design["rows"]))
    save(report, {"preregistration_sha256": design["plan_sha256"], "results": results})


def audit(work: Path) -> None:
    original = json.loads((work / "results.json").read_bytes())
    ordered = sorted(original["results"], key=lambda row: (row["condition"], row["task"]))
    results = [audit_cell(work, {key: row[key] for key in ("alias", "condition", "task")},
                          elapsed=row.get("elapsed_seconds", 0)) for row in ordered]
    save(work / "audited-results.json", {"preregistration_sha256": original["preregistration_sha256"],
                                        "results": results})


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("operation", choices=("prepare", "run", "audit"))
    cli.add_argument("--work", type=Path, required=True)
    cli.add_argument("--ewk", type=Path)
    options = cli.parse_args()
    if options.operation == "prepare":
        if options.ewk is None:
            cli.error("prepare requires --ewk for the public fixture")
        prepare(options.work.resolve(), options.ewk.resolve())
    elif options.operation == "run":
        run(options.work.resolve())
    else:
        audit(options.work.resolve())
