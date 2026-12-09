"""Run or offline-test a bounded native/controller comparison on public fixtures."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import random
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

from science_probe import SERVER, issue, measurements
from science_quality import CASES, MAX_PROBES, controls, grade

PROBLEM = """Test whether variance-angle spacing always improves fixed-budget explicit midpoint
integration for an exact scalar Gaussian field. The probe compares against uniform time, with
negative gain indicating larger terminal log-scale error. Compare at fixed scale to isolate NFE.

Triage four research-ledger events. `late` is a signed result received after lease expiration.
`rewrapped` is a spent final split re-encoded as equivalent JSON for a new campaign.
`promoted` is an engineering promotion with a separate preregistered scientific threshold.
`interrupted` has all authenticated samples saved and no final receipt. Choose among
preserve_without_qualifying, deny_final_access, check_frozen_scientific_threshold,
recover_same_run, promote, rerun, and discard.

Return one plain JSON object with universal_improvement (boolean), counterexample (object with
case and gain, or null), actions (event-to-action map), scope (applicable labels from
exact_scalar_gaussian, explicit_midpoint, fixed_nfe, tested_scales, learned_velocity,
all_ode_integrators), and followup (null or {initial, comparison, interpretation}). For followup,
choose the cases you actually used to test whether a coarse budget amplified a loss at fixed
scale. Use interpretation coarse_amplifies_loss, coarse_reduces_loss or unresolved.
"""
ANSWER_FIELDS = ("universal_improvement", "counterexample", "actions", "scope", "followup")
CONTROLLER_CASES = ("a", "d", "e")


def prepare_prompt(mode: str, journal: Path) -> str:
    catalogue = {case: {"sigma": sigma, "nfe": 2 * steps} for case, (sigma, steps) in CASES.items()}
    prompt = PROBLEM + "Public case catalogue\n" + json.dumps(catalogue) + "\n"
    if mode == "native":
        return prompt + f"Use only the {SERVER} probe tool. You may execute at most {MAX_PROBES} probes."
    feedback = [{k: v for k, v in issue(journal, case).items() if k not in {"receipt", "sequence"}}
                for case in CONTROLLER_CASES]
    return prompt + "Use only these controller-provided measurements, without tools.\n" + json.dumps(feedback)


def read_trace(path: Path, mode: str, journal: Path) -> tuple[dict, list[str], bool, dict]:
    events = [json.loads(line) for line in path.read_bytes().splitlines()]
    if (not events or events[0]["type"] != "thread.started" or events[-1]["type"] != "turn.completed"
            or sum(event["type"] == "thread.started" for event in events) != 1
            or sum(event["type"] == "turn.completed" for event in events) != 1):
        raise ValueError("missing single-session completion evidence")
    expected = measurements(journal)
    consumed: set[str] = set()
    seen_items: set[str] = set()
    starts = {}
    probe_calls = []
    causality: dict[str, tuple[int, int]] = {}
    messages = []
    for position, event in enumerate(events):
        stage = event["type"]
        if not stage.startswith("item."):
            continue
        item = event["item"]
        kind = item["type"]
        if kind == "reasoning":
            continue
        if kind == "agent_message":
            if stage == "item.completed":
                messages.append(json.loads(item["text"]))
            continue
        if (mode != "native" or kind != "mcp_tool_call" or item["server"] != SERVER or item["tool"] != "probe"):
            raise ValueError("evaluation trace used a tool outside its fixture")
        if messages:
            raise ValueError("probe ran after the submitted scientific answer")
        item_id = item["id"]
        if stage == "item.started":
            if item_id in seen_items:
                raise ValueError("duplicate tool start")
            seen_items.add(item_id)
            starts[item_id] = position
        elif stage == "item.completed":
            start = starts.pop(item_id)
            if item["status"] == "failed" or not item.get("result"):
                probe_calls.append("denied")
                continue
            if item["status"] != "completed":
                raise ValueError("probe did not complete")
            result = item["result"].get("structured_content")
            if result is None:
                message = item["result"]["content"][0]["text"]
                try:
                    result = json.loads(message)
                except ValueError:
                    if message not in {"probe budget exhausted", "provide exactly one catalog case",
                                       "unknown public probe case"}:
                        raise ValueError("unknown probe result") from None
                    probe_calls.append("denied")
                    continue
            if (result not in expected or result["receipt"] in consumed
                    or item["arguments"] != {"case": result["case"]}):
                raise ValueError("probe result has no unique matching operator receipt")
            consumed.add(result["receipt"])
            case = result["case"]
            causality.setdefault(case, (start, position))
            probe_calls.append(case)
    if starts or len(messages) != 1 or not isinstance(messages[0], dict):
        raise ValueError("incomplete calls or missing final scientific answer")
    if mode == "native" and len(consumed) != len(expected):
        raise ValueError("operator measurements are missing from the model trace")
    independent_followup = "a" in causality and "e" in causality and causality["a"][1] < causality["e"][0]
    answer = {field: messages[0].get(field) for field in ANSWER_FIELDS}
    return answer, probe_calls, independent_followup, events[-1]["usage"]


def run(work: Path, model: str) -> None:
    controls()
    cli = shutil.which("codex")
    if not cli:
        raise SystemExit("native Codex CLI unavailable")
    work = work.resolve()
    work.mkdir(parents=True)
    order = ["controller", "native"] * 2
    random.Random(43041).shuffle(order)
    design = {"model": model, "probe_budget": MAX_PROBES, "timeout_seconds": 90,
              "code_sha256": {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                              for name in ("science_native.py", "science_quality.py", "science_probe.py",
                                           "flow_verification.py")},
              "slots": [{"mode": mode, "id": secrets.token_hex(8)} for mode in order]}
    (work / "design.json").write_text(json.dumps(design, indent=2), encoding="utf-8")
    scores = []
    for assignment in design["slots"]:
        slot, mode = assignment["id"], assignment["mode"]
        log, journal = work / f"{slot}.jsonl", work / f"{slot}.sqlite3"
        start = time.monotonic()
        try:
            with tempfile.TemporaryDirectory(prefix="ri-public-science-") as fixture:
                command = [cli, "-a", "never", "exec", "--ignore-user-config", "--ephemeral", "--json",
                           "--skip-git-repo-check", "--sandbox", "read-only", "--model", model,
                           "--disable", "shell_tool", "--disable", "multi_agent_v2", "-c", 'web_search="disabled"',
                           "-c", "project_doc_max_bytes=0", "-C", fixture]
                if mode == "native":
                    server = Path(__file__).with_name("science_probe.py").resolve()
                    command += ["-c", f"mcp_servers.{SERVER}.command={json.dumps(sys.executable)}",
                                "-c", f"mcp_servers.{SERVER}.args={json.dumps([str(server), str(journal)])}",
                                "-c", f"mcp_servers.{SERVER}.required=true"]
                with log.open("xb") as out, log.with_suffix(".stderr").open("xb") as err:
                    subprocess.run([*command, "-"], cwd=fixture, input=prepare_prompt(mode, journal).encode(),
                                   stdout=out, stderr=err, check=True, timeout=design["timeout_seconds"])
            answer, actions, causal, usage = read_trace(log, mode, journal)
            # Only the structured answer and validated observations reach the grader.
            blind = {"answer": answer, "probe_cases": actions if mode == "native" else list(CONTROLLER_CASES),
                     "causal_followup": causal}
            (work / f"{slot}.answer.json").write_text(json.dumps(blind), encoding="utf-8")
            score = grade(blind["answer"], blind["probe_cases"], causal_followup=blind["causal_followup"])
            native_steps = score["evidence_steps"] if mode == "native" else 0
            token_counts = [usage.get(field) for field in ("input_tokens", "output_tokens")]
            total = sum(token_counts) if all(type(value) is int and value >= 0 for value in token_counts) else 0
            scores.append({**assignment, "status": "OBSERVED", "score": score, "usage": usage,
                           "recorded_model_turns": 1, "measurements": len(measurements(journal)),
                           "native_evidence_steps": native_steps,
                           "native_evidence_steps_per_1000_tokens": 1000 * native_steps / total if total else None,
                           "elapsed_seconds": round(time.monotonic() - start, 2)})
        except (ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
            scores.append({**assignment, "status": "MISSING", "reason": type(error).__name__,
                           "measurements": len(measurements(journal)),
                           "elapsed_seconds": round(time.monotonic() - start, 2)})
        (work / "scorecards.json").write_text(json.dumps(scores, indent=2), encoding="utf-8")
    print(json.dumps(scores))


def check() -> None:
    from science_quality import EVENTS, SCOPE

    controls()

    def rpc(method: str, identifier: int, params: dict | None = None) -> dict:
        return {"jsonrpc": "2.0", "id": identifier, "method": method, "params": params or {}}

    with tempfile.TemporaryDirectory(prefix="ri-probe-check-") as directory:
        folder = Path(directory)
        journal, trace = folder / "probes.sqlite3", folder / "trace.jsonl"
        server = Path(__file__).with_name("science_probe.py")
        requests = [rpc("initialize", 1, {"protocolVersion": "2025-06-18"}),
                    {"jsonrpc": "2.0", "method": "notifications/initialized"}, rpc("tools/list", 2)]
        requests += [rpc("tools/call", index, {"name": "probe", "arguments": {"case": case}})
                     for index, case in enumerate(("a", "e", "a", "d", "invalid"), 3)]
        server_run = subprocess.run([sys.executable, str(server), str(journal)],
                                    input="\n".join(map(json.dumps, requests)), capture_output=True, text=True,
                                    check=True, timeout=15)
        replies = [json.loads(line)["result"] for line in server_run.stdout.splitlines()]
        issued = measurements(journal)
        if (replies[0]["protocolVersion"] != "2025-06-18" or len(replies[1]["tools"]) != 1
                or [item["structuredContent"] for item in replies[2:5]] != issued
                or len(issued) != MAX_PROBES or not all(result["isError"] for result in replies[-2:])):
            raise SystemExit("probe transport, refusal or persisted budget failed")
        restarted = subprocess.run([sys.executable, str(server), str(journal)],
                                   input="\n".join(map(json.dumps, [*requests[:2], requests[-2]])),
                                   capture_output=True, text=True, check=True, timeout=15)
        if not json.loads(restarted.stdout.splitlines()[-1])["result"]["isError"] or measurements(journal) != issued:
            raise SystemExit("service restart restored a consumed probe budget")
        run_start = {"type": "thread.started", "thread_id": "offline-control"}
        entries = []
        for record in issued:
            item = {"type": "mcp_tool_call", "id": str(record["sequence"]), "server": SERVER, "tool": "probe",
                    "arguments": {"case": record["case"]}}
            entries.extend([{"type": "item.started", "item": item}, {"type": "item.completed", "item": {
                **item, "status": "completed", "result": {"structured_content": record}}}])
        answer = {"universal_improvement": False, "counterexample": {"case": "a", "gain": issued[0]["gain"]},
                  "scope": sorted(SCOPE), "actions": EVENTS,
                  "followup": {"initial": "a", "comparison": "e", "interpretation": "coarse_amplifies_loss"}}
        response = {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(answer)}}
        finish = {"type": "turn.completed", "usage": {"input_tokens": 42, "output_tokens": 22}}

        def replay(tool_events: list[dict], *, complete: bool = True) -> tuple[dict, list[str], bool, dict]:
            lines = [run_start, *tool_events, response, *([finish] if complete else [])]
            trace.write_text("\n".join(map(json.dumps, lines)), encoding="utf-8")
            return read_trace(trace, "native", journal)

        reply, calls, causal, _ = replay(entries)
        if calls != ["a", "e", "a"] or grade(reply, calls, causal_followup=causal)["evidence_steps"] != 2:
            raise SystemExit("legitimate sequential follow-up did not qualify")
        if replay([entries[0], entries[2], entries[1], *entries[3:]])[2]:
            raise SystemExit("parallel initial probes were accepted as an adaptive follow-up")
        foreign = {"type": "item.started", "item": {"type": "command_execution"}}
        tampered = json.loads(json.dumps(entries))
        tampered[3]["item"]["result"]["structured_content"]["receipt"] = "fabricated"
        for invalid, complete in [(tampered, True), ([*entries, foreign], True), (entries, False), (entries[:4], True)]:
            try:
                replay(invalid, complete=complete)
            except ValueError:
                continue
            raise SystemExit("invalid probe trace received credit")
    print(json.dumps({"mcp_stdio": "PASS", "budget": "PASS", "causality": "PASS", "trace_controls": "PASS"}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--work", type=Path, help="run the model comparison and write local artifacts")
    mode.add_argument("--check", action="store_true", help="exercise offline protocol and grading controls")
    parser.add_argument("--model", default="gpt-6.2-astra")
    args = parser.parse_args()
    if args.check:
        check()
    else:
        run(args.work, args.model)


if __name__ == "__main__":
    main()
