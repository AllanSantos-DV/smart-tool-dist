"""Ties the daemon's children to the daemon: on Windows the process enters a job object that kills every process in it
when the last handle closes, and the system closes that handle when the process ends, however it ends (a hard kill,
a crash, the installer's Stop-Process), so no helper (Playwright's node server, the code-graph worker, converters,
audits) stays behind as an orphan holding memory.

A process that must outlive the daemon is created with `breakaway_flag()` among its creation flags.

Limit: only Windows binds the children to the daemon. Elsewhere there is no job: POSIX children keep the session they
were started in (`start_new_session`), the daemon does not watch for its parent, and a hard-killed daemon leaves its
helpers running. `orphans.reap` does not collect them there: the kernel reparents them to pid 1, which exists."""
import subprocess

import process_limits

_job = None


def enter(log):
    """Puts this process in a kill-on-close job that lets CREATE_BREAKAWAY_FROM_JOB children leave it. Nested jobs are
    fine (Windows 8 and later), so a process the system or a launcher already placed in a job still enters ours.

    Parameters: log (callable taking one line). Returns: True when the process is in the job; False on a platform
    without jobs or when the system refuses it, in which case one line says children are not bound and the daemon goes
    on."""
    global _job
    if _job is not None:
        return True
    if not hasattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB"):
        return False
    import ctypes
    from ctypes import wintypes
    try:
        kernel32, job = process_limits.kill_on_close_job(breakaway_ok=True)
        current_process = wintypes.HANDLE(-1)  # the pseudo-handle of the calling process
        if not kernel32.AssignProcessToJobObject(wintypes.HANDLE(job), current_process):
            raise ctypes.WinError(ctypes.get_last_error())
    except OSError as exc:
        log(f"children are not bound to the daemon (job object refused: {exc}); a hard stop of the daemon can leave them running")
        return False
    _job = (kernel32, job)
    return True


def breakaway_flag():
    """The creation flag for a child that must survive this process: CREATE_BREAKAWAY_FROM_JOB while this process is in
    its job, else 0. Without a job the flag would make the creation fail (access denied) where the parent's own job
    does not allow breakaway."""
    return subprocess.CREATE_BREAKAWAY_FROM_JOB if _job is not None else 0
