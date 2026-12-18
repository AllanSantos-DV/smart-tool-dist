"""Collects the helpers an earlier daemon left behind: processes of this installation whose parent no longer exists
(the daemon was killed hard, the machine ran out of memory, a client died). Recognition is by command line and install
folder only, never by image name: a process counts when its command line names the installation's folder, and the
parent it was started by is gone or was replaced by an unrelated process that reused its pid.

Windows only in effect: there a process keeps the pid of its dead parent. On POSIX the kernel reparents an orphan to
pid 1 (or a subreaper), which exists, so `find` never sees one and `reap` ends nothing.

What is never taken: this process and its ancestors, and the long-lived programs of the installation that are started
detached on purpose (the daemon, the tray, the update screen, the installer and uninstaller)."""
import os
import re
import signal
import time

import process_table

HEAD_CHARS = 300
_PROTECTED = re.compile(r"(?:^|[\\/\"'\s])(?:smart_tool_daemon|tray|update_splash|install|uninstall)\.py(?=$|[\"'\s])",
                        re.IGNORECASE)


def _spelling(text):
    return text.lower().replace("/", "\\")


def _folder_pattern(install_dir):
    """The regex that finds the installation folder, in either spelling the system may print it, only where the folder
    name ends (a sibling folder that merely starts with the same text is another installation)."""
    spellings = {_spelling(os.path.abspath(install_dir)).rstrip("\\"), _spelling(os.path.realpath(install_dir)).rstrip("\\")}
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(item) for item in sorted(spellings)) + r")(?=[\\\"'\s]|$)")


def find(install_dir, rows, me):
    """The orphans of the installation in `rows` (a `process_table.snapshot`), as the rows themselves.

    Parameters: install_dir (the folder the running code lives in), rows, me (this process's pid). Returns: list of
    Process, never including `me`, its ancestors or the programs this module protects. A parent that is absent from
    `rows` marks an orphan, which only Windows leaves (POSIX reparents to pid 1, which is present)."""
    by_pid = {row.pid: row for row in rows}
    kept, walker = set(), me
    while walker in by_pid and walker not in kept:
        kept.add(walker)
        walker = by_pid[walker].ppid
    inside = _folder_pattern(install_dir)
    found = []
    for row in rows:
        if row.pid in kept or not row.command or not inside.search(_spelling(row.command)):
            continue
        if _PROTECTED.search(row.command):
            continue
        parent = by_pid.get(row.ppid)
        reused = parent is not None and parent.started and row.started and parent.started > row.started
        if parent is None or reused:
            found.append(row)
    return found


def reap(install_dir, log, grace_s=3, timeout=process_table.LIST_TIMEOUT_S):
    """Ends the orphans of the installation, with one log line per process (pid, parent, start of its command line).
    Failing soft: when the process listing cannot run, one line says why and nothing is ended. Effective on Windows only.

    Parameters: install_dir, log (callable taking one line), grace_s (seconds to wait for each to end before forcing it
    where the platform has a gentler signal), timeout (for the process listing). Returns: the pids that ended."""
    try:
        rows = process_table.snapshot(timeout)
    except (OSError, RuntimeError) as exc:
        log(f"orphans not reaped: {exc}")
        return []
    found = find(install_dir, rows, os.getpid())
    unreachable = {}
    for row in found:
        try:
            os.kill(row.pid, signal.SIGTERM)
        except OSError as exc:
            unreachable[row.pid] = exc
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline and any(process_table.pid_alive(row.pid) for row in found):
        time.sleep(0.1)
    reaped = []
    for row in found:
        head = row.command[:HEAD_CHARS]
        if process_table.pid_alive(row.pid) and hasattr(signal, "SIGKILL"):
            try:
                os.kill(row.pid, signal.SIGKILL)
            except OSError as exc:
                unreachable[row.pid] = exc
        if process_table.pid_alive(row.pid):
            log(f"orphan pid {row.pid} (parent {row.ppid} gone) could not be ended: "
                f"{unreachable.get(row.pid, 'it kept running')}: {head}")
        else:
            reaped.append(row.pid)
            log(f"orphan reaped: pid {row.pid} (parent {row.ppid} gone): {head}")
    return reaped
