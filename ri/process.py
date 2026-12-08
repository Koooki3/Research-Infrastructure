"""Bound output while the owned evaluator is running."""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from .windows_job import Job

@dataclass(frozen=True)
class Capture:
    exit_code: int | None
    stop_reason: str | None
    streams: dict[str, bytes]


def capture(argv: list[str], cwd: Path, env: dict[str, str], timeout: float, limit: int) -> Capture:
    streams: dict[str, bytes] = {}
    overflow = threading.Event()
    deadline = time.monotonic() + timeout

    def drain(name: str, source: BinaryIO) -> None:
        with source:
            chunks = bytearray()
            while len(chunks) <= limit:
                piece = source.read1(min(4096, limit + 1 - len(chunks)))  # type: ignore[attr-defined]
                if not piece:
                    break
                chunks.extend(piece)
                if len(chunks) > limit:
                    overflow.set()
            streams[name] = bytes(chunks)

    process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               start_new_session=os.name == "posix",
                               creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
    assert process.stdout is not None and process.stderr is not None and process.stdin is not None
    job = None
    try:
        if os.name == "nt":
            job = Job(process.pid)
        with process.stdin as stdin:
            stdin.write(b"1")
    except BaseException:
        if job is not None:
            job.close()
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        process.stdout.close()
        process.stderr.close()
        process.stdin.close()
        raise
    threads = [threading.Thread(target=drain, args=pair, daemon=True) for pair in
               (("stdout", process.stdout), ("stderr", process.stderr))]
    for thread in threads:
        thread.start()
    reason = None
    try:
        while process.poll() is None or any(thread.is_alive() for thread in threads):
            remaining = deadline - time.monotonic()
            if overflow.is_set() or remaining <= 0:
                reason = "output_limit" if overflow.is_set() else "timeout"
                break
            overflow.wait(min(remaining, 0.01))
    finally:
        if job is not None:
            job.close()
        elif reason is not None or process.poll() is None:
            _stop(process)
        process.wait(timeout=5)
        for thread in threads:
            thread.join(timeout=0.25)
    if overflow.is_set():
        reason = "output_limit"
    return Capture(process.returncode, reason, {name: streams.get(name, b"") for name in ("stdout", "stderr")})


def _stop(process: subprocess.Popen[bytes]) -> None:
    if os.name == "posix":
        try:
            getattr(os, "killpg")(process.pid, getattr(signal, "SIGKILL"))
        except ProcessLookupError:
            pass
    elif process.poll() is None:
        process.kill()
