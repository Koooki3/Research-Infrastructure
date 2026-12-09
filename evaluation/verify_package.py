"""Build and exercise the installed console script outside the checkout."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def call(argv: list[str], cwd: Path, env: dict[str, str]) -> None:
    subprocess.run(argv, cwd=cwd, env=env, check=True, timeout=60)


def main() -> None:
    work = ROOT / "work"
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="package-", dir=work) as directory:
        folder = Path(directory)
        env = dict(os.environ, TMP=str(folder), TEMP=str(folder), TMPDIR=str(folder),
                   PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_INDEX="1", PIP_NO_CACHE_DIR="1")
        env.pop("PYTHONPATH", None)
        call([sys.executable, "-m", "pip", "wheel", "--no-build-isolation", "--no-deps",
              "--wheel-dir", str(folder), str(ROOT)], folder, env)
        (wheel,) = folder.glob("*.whl")
        venv = folder / "venv"
        call([sys.executable, "-m", "venv", str(venv)], folder, env)
        bin_dir = venv / ("Scripts" if os.name == "nt" else "bin")
        suffix = ".exe" if os.name == "nt" else ""
        python = str(bin_dir / f"python{suffix}")
        call([python, "-m", "pip", "install", "--no-deps", str(wheel)], folder, env)
        entry = str(bin_dir / f"ri{suffix}")
        result = subprocess.check_output([entry, "demo"], cwd=folder, env=env, timeout=20)
        report = json.loads(result)
        if report["result"]["decision"] != "PROMOTE" or len(report["attempts"]) != 1:
            observations = {arm: log["outcome"] for arm, log in report["observation"]["arms"].items()}
            raise SystemExit(f"installed RI did not produce the expected evidence: {observations}")
        print(json.dumps({"installed_demo": "PASS", "trial": report["trial"]["id"]}))


if __name__ == "__main__":
    main()
