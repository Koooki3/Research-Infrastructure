"""Fetch two public EI files at the reviewed commit for remote CI."""
import hashlib
import runpy
from pathlib import Path
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
REVISION = "2d79d28f10515a45264572865da004fc76abd228"
PREFIX = f"https://raw.githubusercontent.com/Koooki3/Engineering-Infrastructure/{REVISION}/"
SCRIPTS = "engineering-workflow-kit/engineering-workflow/scripts/"


def main() -> None:
    target = HERE.parent / "work" / "ci-ei"
    target.mkdir(parents=True, exist_ok=True)
    for name, expected in runpy.run_path(str(HERE / "verify_ei.py"))["PINS"].items():
        with urlopen(f"{PREFIX}{SCRIPTS}{name}", timeout=20) as response:
            content = response.read(1_048_577)
        if hashlib.sha256(content).hexdigest() != expected:
            raise SystemExit(f"upstream EI tool differs from the pinned bytes: {name}")
        (target / name).write_bytes(content)


if __name__ == "__main__":
    main()
