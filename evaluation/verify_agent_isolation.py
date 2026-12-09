"""Real Linux Bubblewrap negative probe verifying OS-level Agent isolation (F61).

Uses RI's pinned Bubblewrap sandbox (`ri.sandbox.run_python`) to verify that an untrusted
Agent process confined inside Bubblewrap cannot read operator.key, cannot read or write
the authoritative SQLite ledger, cannot open the SQLite DB via sqlite3, and has no
external network interfaces (loopback only).
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ri.ledger import Ledger  # noqa: E402
from ri.sandbox import run_python  # noqa: E402

PROBE_SOURCE = """
import pathlib, sqlite3

def solve(request):
    key_path = pathlib.Path(request["key_path"])
    db_path = pathlib.Path(request["db_path"])
    result = {
        "key_readable": False,
        "db_readable": False,
        "db_writable": False,
        "sqlite_open_blocked": True,
        "interfaces": [],
    }
    try:
        key_path.read_bytes()
        result["key_readable"] = True
    except OSError:
        pass
    try:
        db_path.read_bytes()
        result["db_readable"] = True
    except OSError:
        pass
    try:
        with open(db_path, "ab") as handle:
            handle.write(b"x")
        result["db_writable"] = True
    except OSError:
        pass
    try:
        sqlite3.connect(str(db_path)).execute("SELECT 1").fetchall()
        result["sqlite_open_blocked"] = False
    except (OSError, sqlite3.Error):
        pass
    net = pathlib.Path("/sys/class/net")
    if net.is_dir():
        result["interfaces"] = sorted(p.name for p in net.iterdir())
    return result
"""


def main() -> None:
    if sys.platform != "linux" or shutil.which("bwrap") is None:
        raise SystemExit("real OS-level Agent isolation probe requires Linux with Bubblewrap (bwrap)")
    with tempfile.TemporaryDirectory(prefix="ri-agent-iso-") as directory:
        root = Path(directory)
        op_dir = root / "operator"
        scratch = root / "scratch"
        op_dir.mkdir(mode=0o700)
        scratch.mkdir(mode=0o700)
        key_path = op_dir / "operator.key"
        with os.fdopen(os.open(key_path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(secrets.token_bytes(32))
        db_path = op_dir / "ledger.sqlite3"
        ledger = Ledger(db_path)
        ledger.init("algorithm")
        ledger.question("OPERATOR_PRIVATE_CANARY_Q")
        observed = run_python(PROBE_SOURCE, {"key_path": str(key_path), "db_path": str(db_path)},
                              scratch, timeout=15.0)
        if (observed["key_readable"] or observed["db_readable"] or observed["db_writable"]
                or not observed["sqlite_open_blocked"] or observed["interfaces"] not in ([], ["lo"])):
            raise SystemExit(f"Agent OS isolation probe failed: {observed}")
        print(json.dumps({"agent_os_isolation": "PASS", **observed}, sort_keys=True))


if __name__ == "__main__":
    main()
