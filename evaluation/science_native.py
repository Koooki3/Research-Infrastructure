"""Run or offline-test a bounded native/controller comparison on public fixtures."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import random
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

from science_probe import SERVER, issue, measurements
from science_quality import CASES, MAX_PROBES, VALID_FOLLOWUPS, controls, grade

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
FROZEN_CODE = ("science_native.py", "science_quality.py", "science_probe.py", "flow_verification.py")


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
                text = item["text"].strip()
                if messages or text.startswith("{"):
                    messages.append(json.loads(text))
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
    if not isinstance(events[-1].get("usage"), dict):
        raise ValueError("completed turn is missing its usage record")
    answer = {field: messages[0].get(field) for field in ANSWER_FIELDS}
    followup = answer.get("followup")
    independent_followup = False
    if isinstance(followup, dict):
        initial, comparison = followup.get("initial"), followup.get("comparison")
        if (isinstance(initial, str) and isinstance(comparison, str)
                and (initial, comparison) in VALID_FOLLOWUPS
                and initial in causality and comparison in causality):
            independent_followup = causality[initial][1] < causality[comparison][0]
    return answer, probe_calls, independent_followup, events[-1]["usage"]


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _code_digests() -> dict[str, str]:
    return {name: _digest(Path(__file__).with_name(name).read_bytes().replace(b"\r\n", b"\n")) for name in FROZEN_CODE}


def _save(path: Path, value: object) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)


def _journal_digest(journal: Path) -> str:
    return _digest(json.dumps(measurements(journal), sort_keys=True).encode())


def prepare(work: Path, model: str) -> dict:
    controls()
    work.mkdir(parents=True)
    order = ["controller", "native"] * 2
    random.Random(43041).shuffle(order)
    design = {"schema": 2, "model": model, "probe_budget": MAX_PROBES, "timeout_seconds": 90,
              "code_sha256": _code_digests(), "slots": []}
    for mode in order:
        slot = secrets.token_hex(8)
        journal = work / f"{slot}.sqlite3"
        prompt = prepare_prompt(mode, journal).encode()
        (work / f"{slot}.prompt.txt").write_bytes(prompt)
        design["slots"].append({"mode": mode, "id": slot, "prompt_sha256": _digest(prompt),
                                "prepared_journal_sha256": _journal_digest(journal)})
    _save(work / "design.json", design)
    (work / "design.sha256").write_text(_digest((work / "design.json").read_bytes()), encoding="ascii")
    return design


def _load_design(work: Path) -> dict:
    raw = (work / "design.json").read_bytes()
    if (work / "design.sha256").read_text(encoding="ascii").strip() != _digest(raw):
        raise ValueError("frozen design digest differs")
    design = json.loads(raw)
    slots = design["slots"]
    if (design.get("schema") != 2 or design["code_sha256"] != _code_digests()
            or sorted(entry["mode"] for entry in slots) != ["controller", "controller", "native", "native"]
            or len({entry["id"] for entry in slots}) != 4
            or any(not re.fullmatch(r"[0-9a-f]{16}", entry["id"]) for entry in slots)
            or design["probe_budget"] != MAX_PROBES or design["timeout_seconds"] != 90):
        raise ValueError("frozen evaluation design is incompatible with this runner")
    return design


def _artifacts(log: Path, journal: Path) -> dict:
    return {"trace_sha256": _digest(log.read_bytes()), "journal_sha256": _journal_digest(journal)}


def _score_slot(work: Path, assignment: dict) -> tuple[dict, dict | None]:
    slot, mode = assignment["id"], assignment["mode"]
    log, journal = work / f"{slot}.jsonl", work / f"{slot}.sqlite3"
    base = {"id": slot, "mode": mode}
    marker = work / f"{slot}.dispatch.json"
    receipt_path = work / f"{slot}.receipt.json"
    try:
        base["measurements"] = len(measurements(journal))
        if not marker.exists():
            return {**base, "status": "NOT_RUN"}, None
        if not receipt_path.exists():
            return {**base, "status": "MISSING", "reason": "unsettled_dispatch"}, None
        receipt = json.loads(receipt_path.read_bytes())
        if (receipt["artifacts"] != _artifacts(log, journal)
                or receipt["prompt_sha256"] != assignment["prompt_sha256"]
                or receipt["prompt_sha256"] != _digest((work / f"{slot}.prompt.txt").read_bytes())
                or json.loads(marker.read_bytes()) != assignment
                or (mode == "controller" and receipt["artifacts"]["journal_sha256"] != assignment["prepared_journal_sha256"])):
            return {**base, "status": "INVALID", "reason": "evidence_digest_mismatch"}, None
        base["elapsed_seconds"] = receipt["elapsed_seconds"]
        if receipt["outcome"] != "OK":
            return {**base, "status": "MISSING", "reason": receipt["outcome"]}, None
        answer, actions, causal, usage = read_trace(log, mode, journal)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
        return {**base, "status": "INVALID", "reason": type(error).__name__}, None
    blind = {"answer": answer, "probe_cases": actions if mode == "native" else list(CONTROLLER_CASES),
             "causal_followup": causal}
    score = grade(answer, blind["probe_cases"], causal_followup=causal)
    native_steps = score["evidence_steps"] if mode == "native" else 0
    token_counts = [usage.get(field) for field in ("input_tokens", "output_tokens")]
    total = sum(token_counts) if all(type(value) is int and value >= 0 for value in token_counts) else 0
    return {**base, "status": "OBSERVED", "score": score, "usage": usage, "recorded_model_turns": 1,
            "native_evidence_steps": native_steps,
            "native_evidence_steps_per_1000_tokens": 1000 * native_steps / total if total else None}, blind


def replay(work: Path) -> list[dict]:
    return [_score_slot(work, slot)[0] for slot in _load_design(work)["slots"]]


def run(work: Path, model: str) -> None:
    cli = shutil.which("codex")
    if not cli:
        raise SystemExit("native Codex CLI unavailable")
    work = work.resolve()
    design = _load_design(work) if work.exists() else prepare(work, model)
    if model != design["model"]:
        raise ValueError("requested model differs from the frozen evaluation design")
    for assignment in design["slots"]:
        slot, mode = assignment["id"], assignment["mode"]
        log, journal = work / f"{slot}.jsonl", work / f"{slot}.sqlite3"
        marker = work / f"{slot}.dispatch.json"
        if marker.exists():
            continue
        prompt = (work / f"{slot}.prompt.txt").read_bytes()
        if (_digest(prompt) != assignment["prompt_sha256"] or _journal_digest(journal) != assignment["prepared_journal_sha256"]):
            raise ValueError("prepared prompt or probe journal differs from the frozen design")
        try:
            _save(marker, assignment)
        except FileExistsError:
            continue
        start = time.monotonic()
        outcome = "OK"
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
                                "-c", f"mcp_servers.{SERVER}.required=true",
                                "-c", f'mcp_servers.{SERVER}.tools.probe.approval_mode="approve"']
                with log.open("xb") as out, log.with_suffix(".stderr").open("xb") as err:
                    subprocess.run([*command, "-"], cwd=fixture, input=prompt,
                                   stdout=out, stderr=err, check=True, timeout=design["timeout_seconds"])
        except (OSError, subprocess.SubprocessError) as error:
            outcome = type(error).__name__
        if log.is_file():
            _save(work / f"{slot}.receipt.json", {"outcome": outcome, "elapsed_seconds": round(time.monotonic() - start, 2),
                                                  "prompt_sha256": assignment["prompt_sha256"],
                                                  "artifacts": _artifacts(log, journal)})
    scores = []
    for assignment in design["slots"]:
        score, blind = _score_slot(work, assignment)
        scores.append(score)
        if blind is not None:
            (work / f"{assignment['id']}.answer.json").write_text(json.dumps(blind), encoding="utf-8")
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
        progress = {"type": "item.completed", "item": {"type": "agent_message", "text": "I will measure the first case."}}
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

        def replay_trace(tool_events: list[dict], *, complete: bool = True) -> tuple[dict, list[str], bool, dict]:
            lines = [run_start, progress, *tool_events, response, *([finish] if complete else [])]
            trace.write_text("\n".join(map(json.dumps, lines)), encoding="utf-8")
            return read_trace(trace, "native", journal)

        reply, calls, causal, _ = replay_trace(entries)
        if calls != ["a", "e", "a"] or grade(reply, calls, causal_followup=causal)["evidence_steps"] != 2:
            raise SystemExit("legitimate sequential follow-up did not qualify")
        if replay_trace([entries[0], entries[2], entries[1], *entries[3:]])[2]:
            raise SystemExit("parallel initial probes were accepted as an adaptive follow-up")
        foreign = {"type": "item.started", "item": {"type": "command_execution"}}
        tampered = json.loads(json.dumps(entries))
        tampered[3]["item"]["result"]["structured_content"]["receipt"] = "fabricated"
        for invalid, complete in [(tampered, True), ([*entries, foreign], True), (entries, False), (entries[:4], True)]:
            try:
                replay_trace(invalid, complete=complete)
            except ValueError:
                continue
            raise SystemExit("invalid probe trace received credit")

        work = folder / "evaluation"
        design = prepare(work, "offline-control")
        if {slot["status"] for slot in replay(work)} != {"NOT_RUN"}:
            raise SystemExit("prepared slots were counted as dispatched")
        native = next(item for item in design["slots"] if item["mode"] == "native")
        slot = native["id"]
        slot_log, slot_journal = work / f"{slot}.jsonl", work / f"{slot}.sqlite3"
        replay_trace(entries)
        shutil.copyfile(trace, slot_log)
        shutil.copyfile(journal, slot_journal)
        _save(work / f"{slot}.dispatch.json", native)
        _save(work / f"{slot}.receipt.json", {"outcome": "OK", "elapsed_seconds": .25,
                                              "prompt_sha256": native["prompt_sha256"],
                                              "artifacts": _artifacts(slot_log, slot_journal)})
        for other in design["slots"]:
            if other is not native:
                _save(work / f"{other['id']}.dispatch.json", other)
        expected_scores = replay(work)
        observed = next(row for row in expected_scores if row["id"] == slot)
        if (observed["status"] != "OBSERVED" or observed["native_evidence_steps"] != 2
                or sum(row["status"] == "MISSING" for row in expected_scores) != 3):
            raise SystemExit("replay did not distinguish settled and interrupted dispatches")
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch

        with (patch("shutil.which", return_value="offline-control"),
              patch("subprocess.run", side_effect=AssertionError("dispatched slot was submitted twice")),
              redirect_stdout(StringIO())):
            run(work, "offline-control")
        if json.loads((work / "scorecards.json").read_bytes()) != expected_scores:
            raise SystemExit("independent replay diverged from persisted scorecards")
        slot_log.write_bytes(slot_log.read_bytes() + b"\n")
        corrupted = next(row for row in replay(work) if row["id"] == slot)
        if corrupted["status"] != "INVALID" or corrupted["reason"] != "evidence_digest_mismatch":
            raise SystemExit("replay accepted a changed trace")
    print(json.dumps({"mcp_stdio": "PASS", "budget": "PASS", "causality": "PASS", "trace_controls": "PASS",
                      "dispatch_recovery": "PASS", "independent_replay": "PASS"}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--work", type=Path, help="run the model comparison and write local artifacts")
    mode.add_argument("--prepare", type=Path, help="freeze public prompts and design without a model invocation")
    mode.add_argument("--replay", type=Path, help="independently rebuild scorecards without a model invocation")
    mode.add_argument("--check", action="store_true", help="exercise offline protocol and grading controls")
    parser.add_argument("--model", default="gpt-6.2-astra")
    args = parser.parse_args()
    if args.check:
        check()
    elif args.prepare:
        design = prepare(args.prepare, args.model)
        print(json.dumps({"slots": len(design["slots"]), "design_sha256":
                          (args.prepare / "design.sha256").read_text(encoding="ascii")}))
    elif args.replay:
        print(json.dumps(replay(args.replay)))
    else:
        run(args.work, args.model)


if __name__ == "__main__":
    main()
