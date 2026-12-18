"""The machine's process table, for the daemon's own bookkeeping (instance lock, orphan reaping). Windows asks CIM
through a windowless PowerShell; elsewhere `ps`. Every call is bounded by a timeout and raises instead of guessing."""
import collections
import os
import subprocess

Process = collections.namedtuple("Process", "pid ppid started command")

LIST_TIMEOUT_S = 20
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WINDOWS_LISTING = (
    "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
    "Get-CimInstance Win32_Process | ForEach-Object { "
    "($_.ProcessId, $_.ParentProcessId, "
    "$(if ($_.CreationDate) { $_.CreationDate.ToFileTimeUtc() } else { 0 }), "
    "($_.CommandLine -replace '[\\r\\n]+', ' ')) -join [char]9 }"
)


def snapshot(timeout=LIST_TIMEOUT_S):
    """Every process now running, as `Process(pid, ppid, started, command)` (started: a creation timestamp that orders
    processes on this machine, 0 where the platform listing has none; command: the command line, empty when the system
    hides it).

    Raises: OSError when the listing cannot run, RuntimeError when it fails or times out."""
    if os.name == "nt":
        argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_LISTING]
        flags = subprocess.CREATE_NO_WINDOW
    else:
        argv, flags = ["ps", "-eo", "pid=,ppid=,args="], 0
    try:
        result = subprocess.run(argv, capture_output=True, timeout=timeout, creationflags=flags, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"the process listing did not finish in {timeout} s") from exc
    if result.returncode:
        raise RuntimeError(f"the process listing failed (exit {result.returncode}): "
                           f"{result.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return _parse(result.stdout.decode("utf-8", "replace"))


def _parse(text):
    found = []
    for line in text.splitlines():
        if os.name == "nt":
            fields = line.split("\t", 3)
            if len(fields) == 4 and fields[0].strip().isdigit() and fields[1].strip().isdigit():
                found.append(Process(int(fields[0]), int(fields[1]), int(fields[2] or 0), fields[3].strip()))
        else:
            fields = line.split(None, 2)
            if len(fields) >= 2 and fields[0].isdigit() and fields[1].isdigit():
                found.append(Process(int(fields[0]), int(fields[1]), 0, fields[2] if len(fields) > 2 else ""))
    return found


def command_line(pid, timeout=LIST_TIMEOUT_S):
    """The command line of process `pid`, or None when no such process runs. Raises like `snapshot`."""
    return next((row.command for row in snapshot(timeout) if row.pid == pid), None)


def pid_alive(pid):
    """Whether process `pid` is running. Never signals it: Windows maps every signal of `os.kill` to termination. A process
    this user may not query (access denied on Windows, PermissionError elsewhere) exists, so it counts as running."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD()
            return bool(kernel32.GetExitCodeProcess(wintypes.HANDLE(handle), ctypes.byref(code))) \
                and code.value == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(wintypes.HANDLE(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
