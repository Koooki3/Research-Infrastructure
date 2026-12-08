"""Exercise the native worktree and EWK adapter in a disposable Git repository."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ri.contracts import RIError  # noqa: E402
from ri.engineering import check_candidate, create_workspace, git  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ewk", required=True, type=Path)
    args = parser.parse_args()
    root = ROOT / "work"
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ei-runtime-", dir=root) as directory:
        fixture = Path(directory)
        repository, candidate = fixture / "control", fixture / "candidate"
        repository.mkdir()
        git(repository, "init", "-q")
        path = repository / "candidate.json"
        path.write_text('{"method":"euler","steps":16}\n', encoding="utf-8")
        git(repository, "add", "candidate.json")
        git(repository, "-c", "user.name=Public fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "Freeze reference candidate")
        base = create_workspace(repository, candidate, "HEAD")
        proposal = b'{"method":"heun","steps":16}'
        edited = candidate / "candidate.json"
        edited.write_bytes(proposal)
        evidence = fixture / "engineering.json"
        try:
            if check_candidate(candidate, base, args.ewk, evidence, record=True) != proposal:
                raise SystemExit("EI accepted a different configuration")
            edited.write_bytes(b'{"method":"rk4","steps":16}')
            try:
                check_candidate(candidate, base, args.ewk, evidence, record=False)
            except RIError as error:
                if "STALE" not in str(error):
                    raise
            else:
                raise SystemExit("EI accepted stale evidence after a configuration change")
            forbidden = candidate / "evaluator.py"
            forbidden.write_bytes(b"# out of scope fixture\n")
            try:
                check_candidate(candidate, base, args.ewk, evidence, record=False)
            except RIError as error:
                if "one unstaged change" not in str(error):
                    raise
            else:
                raise SystemExit("EI accepted a candidate with out-of-scope code")
            forbidden.unlink()
            git(candidate, "restore", "--", "candidate.json")
            if git(candidate, "status", "--porcelain") or git(repository, "status", "--porcelain"):
                raise SystemExit("rollback failed to return the fixtures to their clean state")
            print(json.dumps({"detached_worktree": "PASS", "ewk_receipt": "PASS",
                              "stale_receipt": "REJECTED", "out_of_scope": "REJECTED", "rollback": "PASS"}))
        finally:
            if candidate.exists() and not git(candidate, "status", "--porcelain"):
                git(repository, "worktree", "remove", str(candidate))


if __name__ == "__main__":
    try:
        main()
    except (RIError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from exc
