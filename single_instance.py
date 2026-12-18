"""One daemon per installation, enforced by the operating system: the daemon holds an exclusive lock on a file in the
data folder for as long as it lives. The system drops the lock when the process ends, however it ends, so a stale lock
never blocks the next start, and no port, health check or registry entry is trusted for the decision (a daemon too
loaded to answer a health check still holds its lock).

The holder writes its pid into the lock file. Windows locks one byte far past the pid text, because a byte-range lock
there is mandatory and would stop other processes from reading the pid; elsewhere `flock` is advisory and the pid stays
readable."""
import os
import re
import shlex
import time

import process_table

DAEMON_SCRIPT = "smart_tool_daemon.py"
_INTERPRETER = re.compile(r"pythonw?(\d+(\.\d+)*)?(\.exe)?|py(\.exe)?", re.IGNORECASE)
_OPTIONS_WITH_VALUE = ("-X", "-W")
_OPTIONS_WITH_CODE = ("-c", "-m")
_SPACED_DAEMON = re.compile(
    r"/(?:[^/]*/)*pythonw?(?:\d+(?:\.\d+)*)?\s+(?:-[XW]\s+\S+\s+|-[^cmXW\s]\S*\s+)*"
    r"/(?:[^\"'/]*/)*" + re.escape(DAEMON_SCRIPT) + r"(?:\s.*)?", re.IGNORECASE)
RETRY_S = 0.1
_LOCK_OFFSET = 1 << 30
_held = None


class AlreadyRunning(RuntimeError):
    """Another process holds the instance lock; `pid` is the holder when the lock file names a live Smart Tool daemon,
    else None."""

    def __init__(self, pid):
        self.pid = pid
        who = f"(pid {pid})" if pid else "(pid unknown)"
        super().__init__(f"another Smart Tool daemon {who} holds the instance lock of this installation")


def _try_lock(handle):
    """True when the exclusive lock was taken without waiting."""
    if os.name == "nt":
        import msvcrt
        handle.seek(_LOCK_OFFSET)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import fcntl
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _basename(path):
    """The last segment of `path`, whichever separator the platform of the command line used."""
    return re.split(r"[\\/]", path)[-1]


def _is_daemon_command(command, windows=os.name == "nt"):
    """Whether `command` is a Python interpreter whose script argument is the daemon script: the name inside the
    arguments of another program, in `-c` code or `-m` is not. A POSIX listing joins the arguments without quoting, so
    when the first word is not an interpreter the line is also read as an absolute interpreter path that holds spaces."""
    try:
        tokens = [token.strip('"') for token in shlex.split(command, posix=not windows)]
    except ValueError:
        return False
    if not tokens or not _INTERPRETER.fullmatch(_basename(tokens[0])):
        return not windows and bool(_SPACED_DAEMON.fullmatch(command))
    arguments = iter(tokens[1:])
    for token in arguments:
        if token in _OPTIONS_WITH_CODE:
            return False
        if token in _OPTIONS_WITH_VALUE:
            next(arguments, None)
        elif not token.startswith("-"):
            return _basename(token).lower() == DAEMON_SCRIPT
    return False


def runs_daemon(pid):
    """Whether process `pid` runs a Smart Tool daemon: a pid that is gone, reused by another program or whose command
    line cannot be listed is not one. Raises like `process_table.command_line`."""
    command = process_table.command_line(pid)
    return bool(command) and _is_daemon_command(command)


def _holder_pid(lock_path):
    """The pid in the lock file when that process runs a Smart Tool daemon, else None. A file that is empty (the holder
    has not written yet), a pid that is gone or reused by another program, or a listing that fails all give None: the
    refusal then does not name a process it cannot vouch for."""
    try:
        with open(lock_path, encoding="ascii") as stream:
            pid = int(stream.read().strip())
        return pid if runs_daemon(pid) else None
    except (OSError, ValueError, RuntimeError):
        return None


def acquire(lock_path, wait_s):
    """Takes the instance lock for the rest of the life of this process and writes this pid into the file.

    Parameters: lock_path (the lock file, created with its folder), wait_s (seconds to keep trying while another process
    holds it: a daemon that is still shutting down in a restart or an update lets go within that time). Raises:
    AlreadyRunning when the lock stays held; OSError when the file cannot be opened."""
    global _held
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    handle = open(os.open(lock_path, os.O_RDWR | os.O_CREAT), "r+", encoding="ascii", newline="")
    deadline = time.monotonic() + wait_s
    while not _try_lock(handle):
        if time.monotonic() >= deadline:
            handle.close()
            raise AlreadyRunning(_holder_pid(lock_path))
        time.sleep(RETRY_S)
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    _held = handle
