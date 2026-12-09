"""Use the existing Linux Bubblewrap provider for untrusted proposal programs."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import Any

from .contracts import RIError, canonical, digest, from_json
from .process import capture

PROVIDER = Path("/usr/bin/bwrap")
INTERPRETER = Path("/usr/bin/python3")
WRAPPER = """
import json, pathlib, resource, runpy, sys
if sys.stdin.buffer.read(1) != b'1':
    raise SystemExit(2)
for limit, ceiling in ((resource.RLIMIT_AS, 256 * 1024**2), (resource.RLIMIT_FSIZE, 1024**2),
                       (resource.RLIMIT_NOFILE, 32)):
    soft, hard = resource.getrlimit(limit)
    bounds = [ceiling] + [value for value in (soft, hard) if value != resource.RLIM_INFINITY]
    cap = min(bounds)
    resource.setrlimit(limit, (cap, cap))
request = json.loads(pathlib.Path('/request.json').read_bytes())
solve = runpy.run_path('/candidate.py')['solve']
print(json.dumps(solve(request), allow_nan=False))
"""


def provider_manifest() -> dict[str, str]:
    if sys.platform != "linux" or not PROVIDER.is_file() or not INTERPRETER.is_file():
        raise RIError("an installed Linux Bubblewrap provider is required for Python Git candidates")
    return {"provider": digest(PROVIDER.read_bytes()), "interpreter": digest(INTERPRETER.read_bytes()),
            "wrapper": digest(WRAPPER.encode())}


def run_python(source: str, request: object, directory: Path, timeout: float) -> Any:
    return from_json(run_python_output(source, request, directory, timeout))


def run_python_output(source: str, request: object, directory: Path, timeout: float) -> bytes:
    provider_manifest()
    with tempfile.TemporaryDirectory(prefix="git-subject-", dir=directory) as temporary:
        root = Path(temporary)
        program = root / "candidate.py"
        data = root / "request.json"
        program.write_text(source, encoding="utf-8")
        data.write_text(canonical(request), encoding="utf-8")
        command = [str(PROVIDER), "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session",
                   "--clearenv", "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
                   "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/bin", "/bin",
                   "--proc", "/proc", "--dev", "/dev", "--dir", "/tmp", "--chdir", "/tmp",
                   "--ro-bind", str(program), "/candidate.py", "--ro-bind", str(data), "/request.json",
                   str(INTERPRETER), "-I", "-S", "-B", "-c", WRAPPER]
        result = capture(command, root, {}, timeout, 8192)
        if result.exit_code != 0 or result.stop_reason:
            raise RIError(f"isolated candidate failed: {result.stop_reason or 'process error'}")
        return result.streams["stdout"]
