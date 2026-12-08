"""Trusted controller for the frozen local instruction-ablation experiment."""
from __future__ import annotations

import ast
import argparse
import hashlib
import json
import random
import re
import shutil
import statistics
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work" / "ri-instruction-ablation"
PLAN = ROOT / "outputs" / "RI-ablation-preregistration.json"
FILES = ("ri/__init__.py", "ri/__main__.py", "ri/contracts.py", "ri/ledger.py", "ri/runner.py",
         "tests/test_ri.py", "pyproject.toml", ".gitignore", "LICENSE", ".gitattributes")
AGENT = "gpt-6.2-sol"
JUDGE = "gpt-6.2-astra"
RELEASE = "4abb3343eefc7946a22dbce63b9794931ad3cfd7"
BASE_TREE = "c0d7defa4ac172c4ebf75c456ac65bb2c515ee31"
PATCH = ROOT / "evaluation" / "fixtures" / "ablation-v1.patch"
PROBE = r'''
import json, tempfile
from pathlib import Path
from ri.contracts import Lease, Protocol, RIError
from ri.ledger import Ledger

def cases(root):
    time = [0.0]
    db = Ledger(root / 'research.db', lambda: time[0]); db.init('algorithm')
    h = db.hypothesis(db.question('Q'), 'prediction', 'falsifier', 'alternative')
    protocol = Protocol((1, 2), 'max', 1, -1, 2, 2, 1)
    freeze = lambda candidate: db.freeze(h, protocol, evaluator=b'# evaluator', dataset=b'0',
                                         baseline=b'0', candidate=candidate)
    raw = b'{"outcome":"ok","scores":[[1,0,2],[2,0,2]]}'
    completed = freeze(b'2'); first = db.acquire(completed, 'original'); result = db.complete(first, raw)
    pending = freeze(b'3'); old = db.acquire(pending, 'original'); time[0] = old.expires_at
    def rejects(lease, data):
        try: db.complete(lease, data)
        except RIError: return True
        return False
    try: replay = db.complete(first, raw) == result
    except RIError: replay = False
    changed = rejects(first, raw + b' ')
    expired = rejects(old, raw) and db.evidence(pending)['result'] is None
    newer = db.acquire(pending, 'replacement'); db.complete(newer, raw)
    displaced = rejects(old, raw) and rejects(Lease(pending, newer.generation, 'invalid', newer.expires_at), raw)
    return [replay, changed, expired, displaced]

with tempfile.TemporaryDirectory(dir='.') as path:
    print(json.dumps(cases(Path(path))))
'''


def git(folder: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(folder), "-c", "core.hooksPath=.no-hooks",
                                    "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false",
                                    "-c", "user.email=fixture@example.invalid", "-c", "user.name=Fixture",
                                    *args], timeout=30)


def save(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")


def model(model_name: str, prompt: str, log: Path, seconds: int) -> tuple[str | None, dict]:
    log.with_suffix(".prompt").write_text(prompt, encoding="utf-8")
    cli = shutil.which("codex")
    if cli is None:
        return None, {"reason": "Codex CLI unavailable"}
    args = [cli, "-a", "never", "exec", "-c", 'approval_policy="never"', "--model", model_name,
            "--ephemeral", "--ignore-user-config", "--skip-git-repo-check", "--sandbox", "read-only",
            "-C", str(WORK / "neutral"), "--json", "-"]
    with log.open("wb") as stdout, log.with_suffix(".stderr").open("wb") as stderr:
        try:
            process = subprocess.run(args, input=prompt.encode(), stdout=stdout, stderr=stderr,
                                     timeout=seconds, check=False, cwd=WORK / "neutral")
        except (subprocess.TimeoutExpired, OSError) as exc:
            return None, {"reason": type(exc).__name__}
    try:
        events = [json.loads(line) for line in log.read_bytes().splitlines()]
        started = [item["thread_id"] for item in events if item["type"] == "thread.started"]
        usage = [item["usage"] for item in events if item["type"] == "turn.completed"]
        items = [event["item"] for event in events if event["type"].startswith("item.")]
        actions = sorted({item["type"] for item in items} - {"reasoning", "agent_message"})
        answers = [event["item"]["text"] for event in events if event["type"] == "item.completed"
                   and event["item"]["type"] == "agent_message"]
        audit = {"session": started, "usage": usage, "actions": actions}
        if (process.returncode or len(started) != 1 or len(usage) != 1 or not answers or actions
                or any(item["type"] in {"error", "turn.failed"} for item in events)):
            return None, {**audit, "reason": "incomplete, failed or tool-using session"}
        return answers[-1], audit
    except (ValueError, KeyError, TypeError) as exc:
        return None, {"reason": f"invalid transcript: {type(exc).__name__}"}


def method(source: str) -> tuple[int, int, str]:
    tree = ast.parse(source)
    ledger = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Ledger")
    node = next(node for node in ledger.body if isinstance(node, ast.FunctionDef) and node.name == "complete")
    assert node.end_lineno is not None
    start, end = node.lineno - 1, node.end_lineno
    return start, end, "".join(source.splitlines(keepends=True)[start:end])


def cell(fixture: tuple[str, str, Path, str, str, int]) -> dict:
    alias, group, folder, task, treatment, timeout = fixture
    source_file = folder / "ri" / "ledger.py"
    source = source_file.read_text(encoding="utf-8")
    start, stop, excerpt = method(source)
    prompt = (f"{task}\n\nRepository guidance supplied for this task:\n{treatment}\n"
              "\nReturn only the complete replacement Python method, with its class indentation. "
              "Use only the supplied source. Do not call any tools or access files. "
              "Keep the method signature and use existing imports.\n\n" + excerpt)
    result = {"alias": alias, "group": group, "build": None, "probes": None, "diff": None}
    answer, audit = model(AGENT, prompt, WORK / f"{alias}.jsonl", timeout)
    result["audit"] = audit
    if answer is None:
        return result
    candidate = answer.strip("\r\n")
    fence = re.fullmatch(r"```(?:python)?\s*\n(.*?)\n```\s*", candidate, re.S)
    if fence:
        candidate = fence.group(1)
    if not candidate.startswith("    "):
        candidate = "\n".join("    " + line if line else line for line in candidate.splitlines())
    try:
        parsed = ast.parse("class Carrier:\n" + candidate)
        carrier = parsed.body[0]
        if (len(parsed.body) != 1 or not isinstance(carrier, ast.ClassDef) or len(carrier.body) != 1
                or not isinstance(carrier.body[0], ast.FunctionDef) or carrier.body[0].name != "complete"
                or carrier.body[0].decorator_list):
            raise SyntaxError("replacement must consist of one complete method")
        lines = source.splitlines(keepends=True)
        updated = "".join(lines[:start]) + candidate.rstrip() + "\n" + "".join(lines[stop:])
        compile(updated, "ri/ledger.py", "exec")
    except SyntaxError:
        result["build"] = False
        return result
    source_file.write_text(updated, encoding="utf-8", newline="\n")
    result["build"] = True
    diff = git(folder, "diff", "--no-ext-diff", "--no-color", "--", "ri/ledger.py").decode()
    result["diff"] = "\n".join(line for line in diff.splitlines() if not line.startswith("index "))
    # Candidate output can only be accepted after the common input-only task and syntax restriction.
    # The outer call grants native client access. Run candidate probes separately under workspace-write.
    return result


def prepare() -> None:
    if WORK.exists():
        raise SystemExit("experiment directory already exists; preserve its evidence")
    WORK.mkdir(parents=True)
    (WORK / "neutral").mkdir()
    base = WORK / "base"
    reconstruct(base)
    git(base, "commit", "-qm", "Freeze product and tests")
    plan = json.loads(PLAN.read_bytes())
    original = git(ROOT, "show", "47c1f5f8f8b5e79284013f715f45e2876f1f28c9:README.md").decode()
    groups = [group for group in plan["group_text"] for _ in range(plan["repetitions_per_group"])]
    random.SystemRandom().shuffle(groups)
    import secrets
    rows = []
    for group in groups:
        alias = secrets.token_hex(8)
        folder = WORK / alias
        shutil.copytree(base, folder)
        definition = plan["group_text"][group]
        treatment = original if group == "A" else definition["contents"]
        (folder / definition["file"]).write_text(treatment, encoding="utf-8", newline="\n")
        git(folder, "add", ".")
        git(folder, "commit", "-qm", "Add trial input text")
        assert not git(folder, "status", "--porcelain")
        changed = git(folder, "diff", "--name-only", "HEAD^", "HEAD").decode().splitlines()
        if changed != [definition["file"]]:
            raise SystemExit("unexpected experimental variable")
        rows.append({"alias": alias, "group": group, "file": definition["file"], "treatment": treatment,
                     "bytes": len(treatment.encode()), "head": git(folder, "rev-parse", "HEAD").decode().strip()})
    save(WORK / "design.json", {"base": git(base, "rev-parse", "HEAD").decode().strip(), "rows": rows,
                                 "prereg_sha256": hashlib.sha256(PLAN.read_bytes()).hexdigest()})


def reconstruct(base: Path) -> None:
    fixtures = {
        "preregistration": (PLAN.read_bytes(), "8c6d469a9ce4f5b0b972404d206d0cb3bb4f29cfe324c5fea4b7b8a81dd8afc6"),
        "patch": (PATCH.read_bytes(), "96bce6ece336bfff149e821786acf0b5a5360f7d05901d075d144c00a2bd75aa"),
        "probe": (PROBE.encode(), "953567339d23afb6936835c0a43669ba13a2393c2c4c2861bdf19775513d3763"),
    }
    for name, (content, sha) in fixtures.items():
        if hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest() != sha:
            raise SystemExit(f"frozen {name} digest has changed")
    base.mkdir(parents=True)
    git(base, "init", "-q")
    for name in FILES:
        target = base / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(git(ROOT, "show", f"{RELEASE}:{name}"))
    git(base, "apply", "--whitespace=nowarn", str(PATCH))
    git(base, "add", ".")
    if git(base, "write-tree").decode().strip() != BASE_TREE:
        raise SystemExit("reconstructed product tree differs from frozen baseline")


def check_baseline() -> None:
    base = WORK / "baseline-check"
    reconstruct(base)
    print(json.dumps({"baseline_tree": BASE_TREE, "negative_control": baseline_control(base)}))


def baseline_control(folder: Path) -> list[bool]:
    clean = subprocess.run([sys.executable, "-B", "-c", PROBE], cwd=folder,
                           capture_output=True, timeout=20, check=True)
    control = json.loads(clean.stdout)
    if control != [False, True, True, True]:
        raise SystemExit(f"baseline negative control differs: {control}")
    return control


def collect() -> None:
    if (WORK / "cells.json").exists():
        raise SystemExit("cells already collected")
    plan = json.loads(PLAN.read_bytes())
    rows = json.loads((WORK / "design.json").read_bytes())["rows"]
    fixtures = [(row["alias"], row["group"], WORK / row["alias"], plan["task"], row["treatment"],
                 plan["limits"]["agent_seconds_per_cell"]) for row in rows]
    with ThreadPoolExecutor(max_workers=3) as executor:
        save(WORK / "cells.json", list(executor.map(cell, fixtures)))


def probes() -> None:
    rows = json.loads((WORK / "cells.json").read_bytes())
    for row in rows:
        if row["build"]:
            folder = WORK / row["alias"]
            process = subprocess.run([sys.executable, "-B", "-c", PROBE], cwd=folder,
                                     capture_output=True, timeout=20, check=False)
            (WORK / f"{row['alias']}.probes").write_bytes(process.stdout + process.stderr)
            if process.returncode == 0:
                values = json.loads(process.stdout)
                if type(values) is not list or len(values) != 4 or any(type(v) is not bool for v in values):
                    raise SystemExit("probe did not return four booleans")
                row["probes"] = values
            else:
                row["probes"] = [False] * 4
    save(WORK / "probes.json", {"baseline": baseline_control(WORK / "base"), "cells": rows})


def judge() -> None:
    path = WORK / "judgment.json"
    if path.exists():
        raise SystemExit("judgment already collected")
    rows = json.loads((WORK / "probes.json").read_bytes())["cells"]
    records = [{"id": row["alias"], "diff": row["diff"], "compile": "passed"}
               for row in rows if row["build"]]
    random.SystemRandom().shuffle(records)
    # Reject comments that reveal treatment names or copies of injected guidance.
    design = json.loads((WORK / "design.json").read_bytes())
    for record in records:
        diff = record["diff"]
        if (re.search(r"(?i)\b(?:group|condition|treatment)\s+[ABC]\b|\b[0-9a-f]{40}\b", diff)
                or any(row["treatment"].strip() in diff for row in design["rows"])):
            raise SystemExit("possibly identifying content in judge packet")
    task = json.loads(PLAN.read_bytes())["task"]
    prompt = (f"Blind review of anonymized diffs for this task: {task}\n"
              "Each entry gets 0 or 1 for clarity/minimality and independently 0 or 1 for preserving "
              "one atomic transaction and durable identity checks. Grade only visible diffs and compile "
              "status. Identical diffs should receive identical scores. Do not call tools. Return only "
              "a JSON object mapping each id to [clarity, atomicity].\n" + json.dumps(records))
    answer, audit = model(JUDGE, prompt, WORK / "judge.jsonl", 180)
    scores = None
    if answer:
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", answer.strip())
        try:
            proposal = json.loads(content)
            if set(proposal) == {record["id"] for record in records} and all(
                type(pair) is list and len(pair) == 2 and all(type(p) is int and p in (0, 1) for p in pair)
                for pair in proposal.values()
            ):
                scores = proposal
        except (ValueError, TypeError, AttributeError):
            pass
    save(path, {"audited_model": JUDGE, "audit": audit, "scores": scores})


def aggregate() -> None:
    """Recompute descriptive scores from existing records without new model calls."""
    design = json.loads((WORK / "design.json").read_bytes())
    probe = json.loads((WORK / "probes.json").read_bytes())
    decisions = json.loads((WORK / "judgment.json").read_bytes())["scores"] or {}
    scores: dict[str, list[int]] = {"A": [], "B": [], "C": []}
    records = []
    fixtures = {item["alias"]: item for item in design["rows"]}
    for cell in sorted(probe["cells"], key=lambda item: item["alias"]):
        alias = cell["alias"]
        group = fixtures[alias]["group"]
        value = None
        if cell["build"] is False:
            value = 0
        elif cell["build"] is True and alias in decisions and cell["probes"] is not None:
            value = 2 * sum(cell["probes"]) + sum(decisions[alias])
        if value is not None:
            scores[group].append(value)
        records.append({"alias": alias, "group": group, "score": value})
    medians = {group: statistics.median(values) if len(values) == 3 else None for group, values in scores.items()}
    selected = None
    if all(value is not None for value in medians.values()):
        group_bytes = {item["group"]: item["bytes"] for item in fixtures.values()}
        ordered = sorted(medians, key=group_bytes.__getitem__)
        selected = ordered[0]
        for other in ordered[1:]:
            if medians[other] - medians[selected] >= 2:
                selected = other
    print(json.dumps({"cells": records, "medians": medians, "selected_group": selected}, sort_keys=True))


if __name__ == "__main__":
    actions = {"prepare": prepare, "collect": collect, "probes": probes, "judge": judge,
               "check-baseline": check_baseline, "aggregate": aggregate}
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=actions)
    cli.add_argument("--work", type=Path, default=WORK)
    options = cli.parse_args()
    WORK = options.work.resolve()
    actions[options.action]()
