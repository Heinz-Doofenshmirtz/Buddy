"""Runner: start a headless Claude Code session, wait for it with a time limit, and stop it.

Shared by code mode and the orchestrator, so there is one place that knows how
a session is started and how it, and anything it started, is killed.
"""
import os
import signal
import subprocess


def start(cmd, cwd, popen=subprocess.Popen):
    """The session gets its own process group, so killing it also kills the commands it ran."""
    return popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                 text=True, start_new_session=True)


def kill(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass


def wait(process, seconds):
    """Returns (stdout, stderr, timed_out). A session past its limit is killed."""
    try:
        out, err = process.communicate(timeout=seconds)
        return out, err, False
    except subprocess.TimeoutExpired:
        kill(process)
        out, err = process.communicate()
        return out, err, True
