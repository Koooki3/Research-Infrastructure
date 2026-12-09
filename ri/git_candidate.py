"""Freeze approved Git code and evaluate its outputs behind the Linux provider."""
from __future__ import annotations

import base64
import importlib.util
import re
import sys
import time
from pathlib import Path, PurePosixPath
from typing import Any

from .contracts import Protocol, RIError, canonical, digest, from_json, number
from .sandbox import run_python_output

OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def snapshot(repository: Path, base: str, revision: str, file: str) -> bytes:
    from .engineering import git

    if not OID.fullmatch(base) or not OID.fullmatch(revision):
        raise RIError("Git candidates require exact commit IDs")
    path = PurePosixPath(file)
    if (path.as_posix() != file or path.is_absolute() or ".." in path.parts
            or not re.fullmatch(r"[a-zA-Z0-9_/.-]+\.py", file) or ".git" in path.parts):
        raise RIError("require an allowed regular Python path")
    actual = git(repository, "rev-parse", "--verify", f"{revision}^{{commit}}").decode().strip()
    if actual != revision:
        raise RIError("candidate identity is not a commit")
    git(repository, "merge-base", "--is-ancestor", base, revision)
    changed = git(repository, "diff", "--name-only", "--no-renames", "-z", base, revision)
    if revision != base and changed != (file + "\x00").encode():
        raise RIError("candidate Git diff exceeds the frozen allowed path")
    indexed = git(repository, "ls-tree", "-z", revision, "--", file)
    if not indexed.startswith(b"100644 blob ") or indexed.count(b"\x00") != 1:
        raise RIError("Git candidate must be a regular non-executable blob")
    source = git(repository, "show", f"{revision}:{file}")
    if len(source) > 131_072:
        raise RIError("candidate source exceeds 128 KiB")
    tree = git(repository, "rev-parse", f"{revision}^{{tree}}").decode().strip()
    return canonical({"base": base, "commit": revision, "tree": tree, "path": file,
                      "source_sha256": digest(source), "source": source.decode("utf-8")}).encode()


def manifest(raw: bytes) -> dict[str, Any]:
    value = from_json(raw)
    if (not isinstance(value, dict) or set(value) != {"base", "commit", "tree", "path", "source_sha256", "source"}
            or any(not isinstance(item, str) for item in value.values())
            or digest(value["source"].encode()) != value["source_sha256"]):
        raise RIError("invalid frozen Git candidate manifest")
    return value


def engineering_check(workspace: Path, base: str, revision: str, file: str,
                      ewk: Path, evidence: Path) -> tuple[bytes, bytes]:
    from .engineering import EWK_SHA256, _invoke, git

    workspace, ewk, evidence = workspace.resolve(strict=True), ewk.resolve(strict=True), evidence.resolve()
    if digest(ewk.read_bytes()) != EWK_SHA256 or evidence.exists() or evidence.is_relative_to(workspace):
        raise RIError("require pinned EWK and a new receipt path outside the worktree")
    if (not (workspace / ".git").is_file()
            or git(workspace, "rev-parse", "--abbrev-ref", "HEAD").strip() != b"HEAD"
            or git(workspace, "rev-parse", "HEAD").decode().strip() != revision
            or git(workspace, "status", "--porcelain=v1", "--untracked-files=all", "--ignored=matching")):
        raise RIError("require a clean detached worktree at the exact candidate commit")
    frozen = snapshot(workspace, base, revision, file)
    if revision == base:
        raise RIError("candidate must modify the approved path")
    evidence.parent.mkdir(parents=True, exist_ok=True)
    args = (sys.executable, str(ewk))
    _invoke(workspace, *args, "run", "--id", "git-candidate-guard", "--evidence", str(evidence),
            "--input", str(ewk), "--input", file, "--timeout", "15", "--", *args, "guard", "--base", base)
    _invoke(workspace, *args, "check", "--evidence", str(evidence), "--require", "git-candidate-guard")
    git(workspace, "diff", "--check", base, revision)
    if frozen != snapshot(workspace, base, revision, file):
        raise RIError("candidate drifted after EI verification")
    return frozen, evidence.read_bytes()


def verify_receipt_binding(raw: bytes, candidate: dict[str, Any]) -> None:
    from .engineering import EWK_SHA256

    receipt = from_json(raw)
    records = receipt.get("records") if isinstance(receipt, dict) else None
    if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
        raise RIError("require the pinned EWK candidate receipt")
    check = records[0]
    if (check.get("id") != "git-candidate-guard" or check.get("status") != "PASS"
            or check.get("state") != candidate["commit"] or check.get("exit_code") != 0
            or check.get("cmd", [])[-3:] != ["guard", "--base", candidate["base"]]
            or not isinstance(check.get("inputs"), dict)
            or check["inputs"].get(candidate["path"]) != candidate["source_sha256"]
            or EWK_SHA256 not in check["inputs"].values()):
        raise RIError("engineering receipt does not bind the exact Git candidate and source")


def observe(root: Path, protocol: Protocol, assets: dict[str, bytes], arm: str,
            deadline: float) -> tuple[dict[str, object], dict[int, float]]:
    """The approved oracle constructs requests and scores outputs outside the candidate namespace."""
    from .runner import evaluator_python

    root.mkdir()
    solver = manifest(assets[arm])
    seed = protocol.seeds[0]
    oracle_path = root / "trusted_oracle.py"
    oracle_path.write_bytes(assets["evaluator"])
    spec = importlib.util.spec_from_file_location("ri_trusted_oracle", oracle_path)
    assert spec is not None and spec.loader is not None
    oracle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(oracle)
    data = from_json(assets["dataset"])
    value: float | None = None
    outcome = "ok"
    timeout = deadline - time.monotonic()
    raw = stderr = b""
    response_bytes = None
    request_hash = None
    try:
        if timeout <= 0:
            outcome = "timeout"
        else:
            request = oracle.request(data, seed)
            request_hash = digest(canonical(request).encode())
            response_bytes = run_python_output(solver["source"], request, root, timeout)
            response = from_json(response_bytes)
            value = number(oracle.score_response(response, data, seed))
            raw = canonical([[seed, value]]).encode()
            request_binary = evaluator_python()
    except (RIError, ValueError, TypeError, KeyError, OSError) as error:
        outcome = "timeout" if time.monotonic() >= deadline else "error"
        stderr = str(error).encode()[:1024]
    streams = {name: {"base64": base64.b64encode(content).decode(), "truncated": False}
               for name, content in (("stdout", raw), ("stderr", stderr))}
    log: dict[str, object] = {"outcome": outcome, "exit_code": 0 if outcome == "ok" else None, "streams": streams}
    if response_bytes is not None:
        log["_candidate_response"] = response_bytes
        log["candidate_request_sha256"] = request_hash
    if value is not None:
        log["oracle_source_sha256"] = digest(assets["evaluator"])
        log["candidate_response_sha256"] = digest(canonical(response).encode())
        log["oracle_interpreter"] = request_binary
    return log, {} if value is None else {seed: value}
