"""Detect games that need reduced desktop integration on Windows."""

from __future__ import annotations

import ctypes
import logging
import sys
import time
from ctypes import wintypes
from functools import cache
from pathlib import Path


# Match game executables, not unrelated QQ, WeGame or browser windows.
GAME_PROCESSES = {
    "valorant.exe": "无畏契约",
    "valorant-win64-shipping.exe": "无畏契约",
    "leagueclient.exe": "英雄联盟",
    "league of legends.exe": "英雄联盟",
    "deltaforceclient-win64-shipping.exe": "三角洲行动",
    "deltaforceclient.exe": "三角洲行动",
    "crossfire.exe": "穿越火线",
    "dnf.exe": "地下城与勇士",
}


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * wintypes.MAX_PATH),
    ]


@cache
def _process_api():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot = kernel.CreateToolhelp32Snapshot
    snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    snapshot.restype = wintypes.HANDLE
    for fn in (kernel.Process32FirstW, kernel.Process32NextW):
        fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
        fn.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    return kernel


_last_snapshot: tuple[float, dict[int, str]] = (0.0, {})


def _process_snapshot() -> dict[int, str]:
    # A system process snapshot provides executable names without opening any game.
    global _last_snapshot
    kernel = _process_api()
    handle = kernel.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        names = {}
        entry = _ProcessEntry(dwSize=ctypes.sizeof(_ProcessEntry))
        more = kernel.Process32FirstW(handle, ctypes.byref(entry))
        while more:
            names[entry.th32ProcessID] = entry.szExeFile
            more = kernel.Process32NextW(handle, ctypes.byref(entry))
        if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise ctypes.WinError(ctypes.get_last_error())
        _last_snapshot = time.monotonic(), names
        return names
    finally:
        kernel.CloseHandle(handle)


def process_name_for_pid(pid: int) -> str:
    """Reuse a recent snapshot for window enumeration. Game checks always refresh it."""
    if not pid or sys.platform != "win32":
        return ""
    created, names = _last_snapshot
    if time.monotonic() - created > 0.1:
        try:
            names = _process_snapshot()
        except OSError:
            return ""
    return names.get(pid, "")


class GameCompatibility:
    def __init__(self, root: Path):
        self.games = GAME_PROCESSES.copy()
        if sys.platform != "win32":
            return
        try:
            lines = (root / "game-compatibility.txt").read_text(encoding="utf-8-sig").splitlines()
        except FileNotFoundError:
            return
        except (OSError, UnicodeError):
            logging.exception("Cannot read game-compatibility.txt")
            return
        for line in lines:
            exe = line.strip()
            if exe.casefold().endswith(".exe") and Path(exe).name == exe:
                self.games.setdefault(exe.casefold(), exe)

    def detected(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            processes = _process_snapshot()
        except OSError:
            # Keep chat and animation available if Windows cannot list processes.
            return True
        return any(exe.casefold() in self.games for exe in processes.values())
