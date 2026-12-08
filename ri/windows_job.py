"""Windows evaluator lifetime, process count and memory limits."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Any


class BasicLimits(ctypes.Structure):
    _fields_ = [
        ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
        ("min_working_set", ctypes.c_size_t), ("max_working_set", ctypes.c_size_t),
        ("active_processes", wintypes.DWORD), ("affinity", ctypes.c_size_t),
        ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD),
    ]


class ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("basic", BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
        ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
    ]


class Job:
    def __init__(self, pid: int):
        dll = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
        self._close = entry(dll, "CloseHandle", (wintypes.HANDLE,), wintypes.BOOL)
        create = entry(dll, "CreateJobObjectW", (wintypes.LPVOID, wintypes.LPCWSTR), wintypes.HANDLE)
        set_info = entry(dll, "SetInformationJobObject", (
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD), wintypes.BOOL)
        open_process = entry(dll, "OpenProcess", (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD), wintypes.HANDLE)
        attach = entry(dll, "AssignProcessToJobObject", (wintypes.HANDLE, wintypes.HANDLE), wintypes.BOOL)
        self._handle = create(None, None)
        try:
            if not self._handle:
                fail()
            limits = ExtendedLimits()
            # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | PROCESS_MEMORY | ACTIVE_PROCESS
            limits.basic.flags = 0x2000 | 0x0100 | 0x0008
            limits.basic.active_processes = 1
            limits.process_memory = 512 * 1024**2
            if not set_info(self._handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                fail()
            # PROCESS_SET_QUOTA | PROCESS_TERMINATE
            child = open_process(0x0100 | 0x0001, False, pid)
            if not child:
                fail()
            try:
                if not attach(self._handle, child):
                    fail()
            finally:
                self._close(child)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self._handle:
            self._close(self._handle)
            self._handle = None


def entry(library: Any, name: str, arguments: tuple[Any, ...], result: Any) -> Any:
    function = getattr(library, name)
    function.argtypes = arguments
    function.restype = result
    return function


def fail() -> None:
    raise getattr(ctypes, "WinError")(getattr(ctypes, "get_last_error")())
