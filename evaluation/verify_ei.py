"""Exercise the pinned, locally installed EI tools against this project."""
import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PINS = {
    "ewk.py": "c52e4a6f991f741931aa47997632672b8d00263cfa1687a314cb6c877bcb6d9f",
    "lifecycle.py": "c7a3502effc692e948ebc98cd3bcec5444ea44a6d4350935bb6b75610b7c1666",
}


def execute(*args: str) -> None:
    subprocess.run([sys.executable, *args], cwd=ROOT, check=True, timeout=120)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scripts", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--base", default="refs/remotes/origin/main")
    args = parser.parse_args()
    for name, sha in PINS.items():
        path = (args.scripts / name).resolve(strict=True)
        if hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            raise SystemExit(f"EI pin mismatch: {name}")
    ewk = str((args.scripts / "ewk.py").resolve())
    lifecycle = str((args.scripts / "lifecycle.py").resolve())
    receipt = args.evidence.resolve()
    if receipt.parent.parent != ROOT or receipt.parent.name != "work" or receipt.exists():
        raise SystemExit("Specify a fresh evidence file directly inside the ignored work directory")
    receipt.parent.mkdir(exist_ok=True)
    execute(lifecycle, "gate", "--base", args.base)
    commands = {
        "repo-guard": [ewk, "guard", "--base", args.base],
        "instruction-lint": ["evaluation/lint_instructions.py"],
        "lint": ["-m", "ruff", "check", "ri", "tests", "evaluation", "examples"],
        "types": ["-m", "mypy"],
        "tests": ["-m", "unittest", "discover", "-s", "tests", "-v"],
        "cli-demo": ["-m", "ri", "--db", str(receipt.with_suffix(".sqlite3")), "demo"],
        "wheel-install": ["evaluation/verify_package.py"],
        "candidate-runtime-ei": ["evaluation/verify_runtime_ei.py", "--ewk", ewk],
        "campaign-mutations": ["evaluation/campaign_mutations.py"],
        "science-probe-controls": ["evaluation/science_native.py", "--check"],
        "science-benchmark": ["evaluation/science_benchmark.py"],
    }
    for name, command in commands.items():
        try:
            execute(ewk, "run", "--evidence", str(receipt), "--id", name, "--timeout", "90",
                    "--input", str(Path(ewk)), "--input", str(Path(lifecycle)), "--",
                    sys.executable, *command)
        except subprocess.CalledProcessError:
            if receipt.is_file():
                entries = json.loads(receipt.read_bytes())["records"]
                for entry in entries:
                    if entry["id"] == name:
                        print(entry["output_tail"], file=sys.stderr)
            raise
    execute(ewk, "check", "--evidence", str(receipt), "--require", ",".join(commands))
    print(json.dumps({"project_ei": "PASS", "checks": list(commands)}))


if __name__ == "__main__":
    main()
