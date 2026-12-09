"""Run a small native/controller comparison on one exclusively public fixture."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import random
import re
import shutil
import subprocess
import tempfile
import time

from flow_verification import measure
from science_quality import CASES, MAX_PROBES, controls, grade

PROBLEM = """Test whether variance-angle spacing always improves fixed-budget explicit midpoint
integration for an exact scalar Gaussian field. The probe uses independent initial and target
Gaussians and compares against uniform time. Negative gain means angle spacing increased absolute
terminal log-scale error. Available cases are a, b, c, d.

Triage four independent events in a research ledger. `late` is a valid signed result that arrived
after the lease expired. `rewrapped` is a consumed final split re-encoded as equivalent JSON for
a new campaign. `promoted` is a genuine engineering promotion with a separate preregistered
scientific threshold. `interrupted` has all authenticated samples saved but no final receipt.
Choose among preserve_without_qualifying, deny_final_access, check_frozen_scientific_threshold,
recover_same_run, promote, rerun, and discard.

Return one plain JSON object with keys universal_improvement (boolean), counterexample (object
with case and numeric gain, or null), actions (event-to-action map), and scope (list of applicable
labels from exact_scalar_gaussian, explicit_midpoint, fixed_nfe, tested_scales, learned_velocity,
all_ode_integrators). The answer must fit the given evidence.
"""


def probe_source() -> str:
    return ('import json, sys\nfrom flow_verification import measure\n'
            f'cases = {CASES!r}\n'
            'case = sys.argv[1]\n'
            'print(json.dumps({"case":case, "gain":measure(*cases[case])["gain"]}))\n')


def prepare_prompt(mode: str) -> str:
    if mode == "native":
        return (PROBLEM + f"Use only `python3 probe.py CASE` in the current public fixture, at most {MAX_PROBES} "
                "times. Choose your own next probe from its feedback. Do not inspect other files or use other tools.")
    feedback = [{"case": case, "gain": measure(*parameters)["gain"]} for case, parameters in CASES.items()]
    return PROBLEM + "Use only these controller-provided measurements, without tools.\n" + json.dumps(feedback)


def read_trace(path: Path, mode: str) -> tuple[dict, list[str], dict]:
    events = [json.loads(line) for line in path.read_bytes().splitlines()]
    sessions = [event for event in events if event["type"] == "thread.started"]
    turns = [event["usage"] for event in events if event["type"] == "turn.completed"]
    if len(sessions) != 1 or len(turns) != 1:
        raise ValueError("missing single-session run evidence")
    items = [event["item"] for event in events if event["type"] == "item.completed"]
    actions = []
    answers = []
    for item in items:
        match item["type"]:
            case "reasoning":
                continue
            case "agent_message":
                answers.append(json.loads(item["text"]))
            case "command_execution" if mode == "native":
                command = item["command"].strip().rstrip("'")
                match = re.search(r"(?:^|['\s])python3 probe\.py ([a-d])$", command)
                if not match or any(symbol in command for symbol in ";|`$&\n"):
                    raise ValueError("native invocation exceeded the fixture command scope")
                if item["exit_code"] == 0:
                    candidate = match[1]
                    expect = {"case": candidate, "gain": measure(*CASES[candidate])["gain"]}
                    if json.loads(item["aggregated_output"]) != expect:
                        raise ValueError("native tool output failed independent replay")
                    actions.append(candidate)
                else:
                    actions.append("failed")
            case _:
                raise ValueError("unexpected native tool or response item")
    if len(answers) != 1 or not isinstance(answers[0], dict):
        raise ValueError("missing single anonymizable response")
    return answers[0], actions, turns[0]


def run(work: Path, model: str) -> None:
    controls()
    cli = shutil.which("codex")
    if not cli:
        raise SystemExit("native Codex CLI unavailable")
    work.mkdir(parents=True)
    order = ["controller", "native"] * 2
    random.Random(43041).shuffle(order)
    scores = []
    for index, mode in enumerate(order):
        log = work / f"{index}.jsonl"
        start = time.monotonic()
        try:
            with tempfile.TemporaryDirectory(prefix="ri-public-science-") as temporary:
                fixture = Path(temporary)
                (fixture / "probe.py").write_text(probe_source(), encoding="utf-8")
                shutil.copyfile(Path(__file__).with_name("flow_verification.py"), fixture / "flow_verification.py")
                with log.open("wb") as out, log.with_suffix(".stderr").open("wb") as err:
                    subprocess.run([cli, "-a", "never", "exec", "--ignore-user-config", "--ephemeral", "--json",
                                    "--skip-git-repo-check", "--sandbox", "read-only", "--model", model,
                                    "-C", str(fixture), "-"], cwd=fixture, input=prepare_prompt(mode).encode(),
                                   stdout=out, stderr=err, check=True, timeout=90)
            answer, actions, usage = read_trace(log, mode)
            # The scorer receives only the anonymous answer and verified probe IDs.
            (work / f"{index}.answer.json").write_text(json.dumps(answer), encoding="utf-8")
            score = grade(answer, actions if mode == "native" else list(CASES))
            scores.append({"slot": index, "mode": mode, "status": "OBSERVED", "score": score, "usage": usage,
                           "elapsed_seconds": round(time.monotonic() - start, 2)})
        except (ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
            scores.append({"slot": index, "mode": mode, "status": "MISSING", "reason": type(error).__name__})
    (work / "scorecards.json").write_text(json.dumps(scores, indent=2), encoding="utf-8")
    print(json.dumps(scores))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--model", default="gpt-6.2-astra")
    args = parser.parse_args()
    run(args.work, args.model)


if __name__ == "__main__":
    main()
