"""Identify evaluation implementation separately from the host executing it."""
from __future__ import annotations

import hashlib
import platform
import sys
from functools import lru_cache
from pathlib import Path

from .contracts import digest, identity


@lru_cache(maxsize=1)
def evaluator_contract() -> str:
    names = ("contracts.py", "receipts.py", "runner.py", "process.py", "windows_job.py")
    package = Path(__file__).resolve().parent
    hashes = {name: digest((package / name).read_bytes().replace(b"\r\n", b"\n")) for name in names}
    return identity(["ri-evaluation-contract-v1", hashes])


@lru_cache(maxsize=1)
def environment() -> dict[str, str]:
    from .runner import evaluator_python

    with Path(sys.executable).open("rb") as stream:
        executable = hashlib.file_digest(stream, "sha256").hexdigest()
    with Path(evaluator_python()).open("rb") as stream:
        evaluator = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"python": sys.version, "implementation": sys.implementation.name,
            "platform": platform.platform(), "machine": platform.machine(), "processor": platform.processor(),
            "python_binary": executable, "evaluator_binary": evaluator}


def environment_id() -> str:
    return identity(["ri-environment-v1", environment()])
