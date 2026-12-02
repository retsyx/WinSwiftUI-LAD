"""The part of Python's `resource` module that LAD's worker uses, for Windows.

Windows Python has no `resource` module. LAD's worker.py bounds the size of
every file an agent-written program can write, just before it runs one:

    _, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (ceiling, ceiling))

On macOS the kernel then fails any write that would take a file past the
limit, whoever makes it, and the process cannot raise the limit again. Windows
has no file size limit for a process, so this module cannot give that. What it
gives instead:

  * The limit itself, with setrlimit's rules: the soft limit may not exceed the
    hard one, and the hard one can be lowered but never raised.
  * From the first finite limit on, a thread looks four times a second at the
    process's standard output and error, when they are files, and at every file
    under the directory LAD names in LAD_MODEL_OUTPUT, which under LAD's sandbox
    is the only place the worker can write. When one has grown past the hard
    limit, it writes a line to standard error and ends the process with status
    153 (128 + SIGXFSZ, how a shell reports the signal that macOS would send).

What that leaves unenforced, and so must be bounded from outside the process
by whoever starts it (the sandbox's job object; see README.md):

  * The write is not refused. A file can pass the limit by whatever is written
    in a quarter of a second, or by any amount in one step (SetEndOfFile); the
    process is ended afterwards and the file stays until LAD removes the folder.
  * The thread needs Python's interpreter lock. A native call that holds it,
    as OpenCascade's exporters do, is not interrupted: a file it writes is seen
    when it returns.
  * The program being bounded runs in the same interpreter and can stop the
    thread. On macOS it cannot lift the kernel's limit.
  * Files outside LAD_MODEL_OUTPUT are not watched, and nothing is watched when
    that variable is not set (a worker run by hand).
  * A child process does not inherit the limit. The sandbox allows none.

Only RLIMIT_FSIZE exists here. Any other name of the real module raises
AttributeError, so that code relying on one fails where it asks.
"""
import os
import stat
import threading

RLIM_INFINITY = 0x7FFFFFFFFFFFFFFF
RLIMIT_FSIZE = 1
error = OSError

_INTERVAL = 0.25
_EXIT_STATUS = 153
_lock = threading.Lock()
_limits = [RLIM_INFINITY, RLIM_INFINITY]
_exempt = {}
_watching = False


def getrlimit(resource):
    if resource != RLIMIT_FSIZE:
        raise ValueError("invalid resource specified")
    with _lock:
        return tuple(_limits)


def setrlimit(resource, limits):
    global _watching
    if resource != RLIMIT_FSIZE:
        raise ValueError("invalid resource specified")
    try:
        soft, hard = (RLIM_INFINITY if value == -1 else value.__index__() for value in limits)
    except (TypeError, ValueError, AttributeError):
        raise ValueError("expected a tuple of 2 integers") from None
    if not 0 <= soft <= RLIM_INFINITY or not 0 <= hard <= RLIM_INFINITY:
        raise ValueError("expected a tuple of 2 integers")
    with _lock:
        if soft > hard:
            raise ValueError("current limit exceeds maximum limit")
        if hard > _limits[1]:
            raise ValueError("not allowed to raise maximum limit")
        _limits[:] = soft, hard
        if hard == RLIM_INFINITY or _watching:
            return
        # A file that is already larger was not written under this limit. As on
        # macOS it may stay; it may not grow.
        _exempt.update((identity, size) for identity, size, _ in _files() if size > hard)
        _watching = True
    threading.Thread(target=_watch, name="RLIMIT_FSIZE", daemon=True).start()


def _files():
    """(identity, size, description) of each file this module can see growing."""
    for descriptor, name in ((1, "standard output"), (2, "standard error")):
        try:
            info = os.fstat(descriptor)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            yield (info.st_dev, info.st_ino), info.st_size, name
    output = os.environ.get("LAD_MODEL_OUTPUT")
    if not output:
        return
    for folder, _, names in os.walk(output):
        for name in names:
            path = os.path.join(folder, name)
            try:
                # A directory entry's size is stale while the file is open; ask the file.
                info = os.stat(path, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                yield (info.st_dev, info.st_ino), info.st_size, path


def _watch():
    wait = threading.Event().wait
    while True:
        hard = _limits[1]
        for identity, size, description in _files():
            if size > hard and size > _exempt.get(identity, 0):
                message = f"LAD CAD engine: {description} grew to {size} bytes, past the {hard}-byte limit for one file.\n"
                try:
                    os.write(2, message.encode("utf-8", "backslashreplace"))
                finally:
                    os._exit(_EXIT_STATUS)
        wait(_INTERVAL)


def __getattr__(name):
    raise AttributeError(f"LAD's Windows runtime provides resource.RLIMIT_FSIZE only; resource.{name} is not available.")
