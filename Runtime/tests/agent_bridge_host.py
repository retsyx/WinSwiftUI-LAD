"""LAD's side of the folder through which the tool adapter reaches it, on Windows.

It stands in for LAD's Engine/tests/agent_bridge_host.py, of the same functions, in the copy of LAD's engine that its
tests run from (README.md, "Checking a built payload"): that file imports fcntl, which this runtime shows to
agent_server.py alone.
"""
import os

import lad_agent_posix as posix


def hold_bridge(control):
    """Lock the bridge folder as LAD does while it runs; returns what ends that."""
    descriptor = posix.open(control, os.O_RDONLY | posix.O_DIRECTORY | posix.O_CLOEXEC)
    posix.flock(descriptor, posix.LOCK_EX)

    def release():
        posix.flock(descriptor, posix.LOCK_UN)
        os.close(descriptor)

    return release


def is_awaited(request):
    """Whether an adapter still waits for LAD's answer to this request file."""
    with open(request, 'rb') as stream:
        try:
            posix.flock(stream, posix.LOCK_SH | posix.LOCK_NB)
        except BlockingIOError:
            return True
        return False
