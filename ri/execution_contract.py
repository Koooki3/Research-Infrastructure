"""Identify evaluation implementation separately from the host executing it."""
from __future__ import annotations

import hashlib
import platform
import sys
import sysconfig
from pathlib import Path

from .contracts import digest, identity


def evaluator_contract() -> str:
    names = ("contracts.py", "receipts.py", "runner.py", "process.py", "windows_job.py", "git_candidate.py", "sandbox.py")
    package = Path(__file__).resolve().parent
    hashes = {name: digest((package / name).read_bytes().replace(b"\r\n", b"\n")) for name in names}
    return identity(["ri-evaluation-contract-v1", hashes])


def environment() -> dict[str, str]:
    from .runner import evaluator_python

    with Path(sys.executable).open("rb") as stream:
        executable = hashlib.file_digest(stream, "sha256").hexdigest()
    with Path(evaluator_python()).open("rb") as stream:
        evaluator = hashlib.file_digest(stream, "sha256").hexdigest()
    library_name = sysconfig.get_config_var("LDLIBRARY")
    library_directory = sysconfig.get_config_var("LIBDIR")
    if sys.platform == "win32":
        library_name = f"python{sys.version_info.major}{sys.version_info.minor}.dll"
        library_directory = str(Path(evaluator_python()).parent)
    library = Path(library_directory) / library_name if library_directory and library_name else None
    if library is not None and library.is_file():
        with library.open("rb") as stream:
            shared = hashlib.file_digest(stream, "sha256").hexdigest()
    else:
        shared = "UNRESOLVED_OR_STATIC"
    return {"python": sys.version, "implementation": sys.implementation.name,
            "platform": platform.platform(), "machine": platform.machine(), "processor": platform.processor(),
            "python_binary": executable, "evaluator_binary": evaluator, "python_shared_library": shared}


def environment_id(snapshot: dict[str, str] | None = None) -> str:
    return identity(["ri-environment-v1", environment() if snapshot is None else snapshot])
