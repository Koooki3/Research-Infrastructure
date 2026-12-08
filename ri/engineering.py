"""EI-backed checks for candidate configurations edited in detached worktrees."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from .campaign import validate_config
from .contracts import RIError, digest, from_json, read_artifact

EWK_SHA256 = "c52e4a6f991f741931aa47997632672b8d00263cfa1687a314cb6c877bcb6d9f"
CANDIDATE = "candidate.json"


def git(repository: Path, *args: str) -> bytes:
    return _invoke(repository, "git", "-c", "core.hooksPath=.ri-disabled-hooks", *args)


def _invoke(cwd: Path, *argv: str) -> bytes:
    result = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=30, check=False)
    if result.returncode:
        error = (result.stderr or result.stdout).decode("utf-8", errors="replace").strip()
        raise RIError(error or f"command failed with exit code {result.returncode}")
    return result.stdout


def create_workspace(repository: Path, target: Path, ref: str) -> str:
    repository = repository.resolve(strict=True)
    target = target.resolve()
    if target == repository or target.is_relative_to(repository / ".git") or target.exists():
        raise RIError("workspace target must be a new directory outside repository metadata")
    revision = git(repository, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()
    git(repository, "cat-file", "-e", f"{revision}:{CANDIDATE}")
    git(repository, "worktree", "add", "--detach", str(target), revision)
    return revision


def candidate_workspace(workspace: Path, base: str) -> bytes:
    workspace = workspace.resolve(strict=True)
    if len(base) != 40 or any(char not in "0123456789abcdef" for char in base):
        raise RIError("require the exact candidate base commit")
    reported = Path(os.fsdecode(git(workspace, "rev-parse", "--show-toplevel").rstrip())).resolve()
    if workspace != reported or git(workspace, "rev-parse", "HEAD").decode().strip() != base:
        raise RIError("candidate worktree identity or base has changed")
    if not (workspace / ".git").is_file() or git(workspace, "rev-parse", "--abbrev-ref", "HEAD").strip() != b"HEAD":
        raise RIError("candidate checkout must be a detached linked worktree")
    changes = git(workspace, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching")
    if changes != f" M {CANDIDATE}\0".encode():
        raise RIError("candidate worktree must contain one unstaged change to candidate.json")
    path = workspace / CANDIDATE
    if path.is_symlink() or not path.is_file():
        raise RIError("candidate configuration must be a regular file")
    return validate_config(read_artifact(path))


def check_candidate(workspace: Path, base: str, ewk: Path, evidence: Path, *, record: bool) -> bytes:
    evidence = evidence.resolve()
    workspace = workspace.resolve(strict=True)
    ewk = ewk.resolve(strict=True)
    if evidence.is_relative_to(workspace) or digest(ewk.read_bytes()) != EWK_SHA256:
        raise RIError("use the pinned EI tool and keep evidence outside the candidate workspace")
    candidate = candidate_workspace(workspace, base)
    args = (sys.executable, str(ewk))
    if record:
        if evidence.exists():
            raise RIError("engineering receipt already exists; choose a new path")
        evidence.parent.mkdir(parents=True, exist_ok=True)
        _invoke(workspace, *args, "run", "--id", "candidate-guard", "--evidence", str(evidence),
                "--input", str(ewk), "--input", CANDIDATE, "--timeout", "15", "--", *args,
                "guard", "--base", base)
    _invoke(workspace, *args, "check", "--evidence", str(evidence), "--require", "candidate-guard")
    if candidate != candidate_workspace(workspace, base):
        raise RIError("candidate changed during the engineering check")
    return candidate


def resolve_capability(setup: Path, state: Path, agent: str, need: str) -> list[dict[str, Any]]:
    """Only ask EI's local resolver. External discovery and activation remain explicit."""
    response = from_json(_invoke(setup.resolve(strict=True).parent, sys.executable, str(setup.resolve()),
                                 "--state", str(state.resolve()), "resolve", "--agent", agent,
                                 "--need", need))
    if not isinstance(response, list) or any(not isinstance(item, dict) for item in response):
        raise RIError("unexpected EI resolver output")
    return response
