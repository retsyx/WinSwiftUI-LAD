"""What LAD's engine uses of macOS that Windows' Python lacks.

Engine/worker.py and Engine/mesh_tools.py are written for macOS. sitecustomize
gives them what follows, and gives nothing of parts 1 to 3 to any other
program. Each part is the real behaviour, not a stand-in that merely does not
fail.

1. FIFOs, in LAD's worker (install()).

   The worker and the app tell each other where they stand through FIFOs in
   the build folder (WinSwiftUI's Docs/darwin-descriptors.md, "FIFOs"). A FIFO
   there is a marker file with a data stream of its own, `wsu.fifo`, which
   holds the name of the Windows pipe behind it, or nothing for a FIFO that is
   only there. The app's side makes and opens them through WinSwiftUI; this is
   the worker's side:

   * os.mkfifo(path, mode) makes a FIFO that is only there. The worker leaves
     one, `.program`, as it starts a design's program, and the app takes its
     presence to mean that what followed may be the program's work; so the
     program must not be able to remove it. In WinSwiftUI's sandbox a process
     can make nothing that it could not remove again, so where the profile
     keeps FIFOs from removal the launcher makes the FIFO for it: the request
     goes down the channel the launcher names in WSU_SANDBOX_BROKER
     (WinSwiftUI's Docs/process-and-sandbox.md, "What the child asks for").
     Without that channel, as outside a sandbox, the marker is made here.
   * Path.is_fifo() is true of a marker.
   * os.open(fifo, os.O_RDONLY | os.O_NONBLOCK) opens the pipe behind a marker
     to read. The app's own open of the FIFO for writing succeeds once this
     has happened and not before, which is how the worker tells the app that
     the copies it wrote are complete. os.O_NONBLOCK exists for that.
   * open(fifo) and io.open(fifo), to read, open that pipe too, so that
     reading a FIFO waits for what its writer sends, and for ever if nobody
     writes, as on a Mac: the worker reads its request with Path.read_text,
     and LAD's tests give it a FIFO for a request that is never to end.
     Without this the read would find the marker, an empty file, and end.

   Opening a FIFO to write, and opening one that is only there, are not
   provided (ENOTSUP, ENXIO): the worker does neither.

2. A crash that is reported as one, in LAD's worker (install()).

   * signal.SIGTRAP and faulthandler.register exist. The worker calls
     faulthandler.register(signal.SIGTRAP, file=2, chain=True) for a trap,
     which on a Mac faulthandler.enable leaves out. On Windows a trap is an
     exception (a breakpoint), and the handler faulthandler.enable installs
     for Windows' exceptions writes the stacks for it as for any other fault.
     So register, given SIGTRAP, sees to it that that handler is on, and has
     nothing more to do. Any other signal is refused: Windows delivers none.
   * abort ends the process as a fault does. With a handler for SIGABRT, which
     faulthandler.enable installs, Windows' C runtime ends an aborting program
     with exit status 3, which reads as an ordinary exit. With SIGABRT ignored
     when faulthandler takes it over, the handler writes the stacks and hands
     on to "ignore", and the C runtime's abort then ends the process as it
     does with no handler: a fast failure, status 0xC0000409, which
     WinSwiftUI's launcher reports to the app as SIGABRT, as a Mac does.
   * signal.SIGKILL exists, and os.kill(pid, signal.SIGKILL) ends a process
     as a Mac's does: at once, with the status WinSwiftUI's launcher reports
     to the app as SIGKILL (0xC0000009). Windows' Python has no SIGKILL, and
     its os.kill ends a process with the signal's number as an ordinary exit
     status. A design's program that ends its own worker so stands for the
     system's ending it, which LAD tells its user apart from a crash.
   * In the sandbox, a refusal reads as a Mac's sandbox words it
     (install(sandboxed=True)). A Mac's sandbox refuses a file with EPERM,
     "[Errno 1] Operation not permitted: '/path'", and LAD tells its user, and
     its tests tell, a design that reached outside its folder by those words.
     WinSwiftUI's sandbox is an AppContainer, where Windows refuses with
     "access denied" (error 5), which Python words "[WinError 5] Access is
     denied" or "[Errno 13] Permission denied". So in a worker whose token is
     an AppContainer's, open, io.open and the os functions a program reaches
     a file with (lad_worker_paths' READING) raise such a refusal as
     PermissionError(EPERM, "Operation not permitted", path). Nothing else
     changes: another error of Windows' that Python also makes a
     PermissionError, a file in use (error 32) for one, stays what it is, and
     outside a sandbox access denied stays Windows' own.
   * a fault shows no dialog and leaves the process waiting for nobody.

3. The deadline timer, for code in a file named mesh_tools.py (system_library()).

   mesh_tools._exit_at ends the process at a deadline with a timer of the
   system's, because a native call that holds the interpreter can be
   interrupted by nothing written in Python. It asks libdispatch for the
   timer through ctypes.CDLL(None), a Mac's own process image. Windows has no
   such image and no libdispatch, and has the same thing under other names: a
   timer-queue timer, whose callback the system calls on a thread of its own.
   ctypes.CDLL(None), called from mesh_tools.py, is an object with the seven
   libdispatch functions and the one libdispatch value that code uses, kept
   by such a timer, and `_exit`, the C runtime's. The handler is called with
   one argument, null, as libdispatch calls it with the timer's context:
   `_exit(0)`.

4. The clock, in every Python of this runtime (monotonic()).

   The app gives the worker deadlines as readings of the clock it reads
   itself, a Mac's CLOCK_UPTIME_RAW: the time the machine has been awake
   since it started. On a Mac that is Python's time.monotonic(). On Windows
   WinSwiftUI reads it from QueryUnbiasedInterruptTimePrecise, and Python's
   time.monotonic() reads another clock, the performance counter, which also
   counts the time asleep: the two differ by all the time the machine has
   slept since it started. So time.monotonic() and time.monotonic_ns() are
   made to read the clock the app reads: Python's own clock, less what it is
   ahead by, which is measured again a few times a second and whenever the
   machine has been asleep.
"""
import os

# A flag of this module's own: no flag of the C runtime, nor of lad_agent_posix, uses this bit.
O_NONBLOCK = 0x04000000
SIGTRAP = 5
SIGKILL = 9

_STREAM = ":wsu.fifo"
_BROKER = "WSU_SANDBOX_BROKER"
_GENERIC_READ = 0x80000000
_OPEN_EXISTING = 3
_ERROR_FILE_NOT_FOUND, _ERROR_PIPE_BUSY = 2, 231

_kernel32 = None


def _windows():
    """kernel32, with the calls this module makes declared."""
    global _kernel32
    if _kernel32 is None:
        import ctypes
        from ctypes import wintypes
        library = ctypes.WinDLL("kernel32", use_last_error=True)
        library.CreateFileW.restype = wintypes.HANDLE
        library.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                        wintypes.DWORD, wintypes.HANDLE]
        library.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        library.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        library.CreateTimerQueueTimer.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                                  wintypes.DWORD, wintypes.DWORD, wintypes.ULONG]
        library.DeleteTimerQueueTimer.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE]
        _kernel32 = library
    return _kernel32


# MARK: 1. FIFOs

# os.open as it is when install() runs: the runtime's own, which reads the app's form of a path.
_os_open = os.open
_os_kill = os.kill


def _marker_stream(path):
    """The name of the stream that makes the file at `path` a FIFO's marker."""
    # Absolute, so that a one-letter name is not read as a drive's.
    return os.path.abspath(os.fspath(path)) + _STREAM


def is_fifo(path):
    """Whether the file at `path` is a FIFO's marker: an empty file with the stream."""
    import stat
    try:
        info = os.stat(path, follow_symlinks=False)
        return stat.S_ISREG(info.st_mode) and info.st_size == 0 and stat.S_ISREG(os.stat(_marker_stream(path)).st_mode)
    except (OSError, ValueError):
        return False


def mkfifo(path, mode=0o666, *, dir_fd=None):
    """Create a FIFO (a named pipe) at path: one that is only there, which in the sandbox the launcher makes."""
    import errno
    import stat
    if dir_fd is not None:
        raise NotImplementedError("LAD's Windows runtime makes a FIFO by its path only")
    channel = os.environ.get(_BROKER)
    if channel:
        _ask_launcher(channel, f"mkfifo {mode & 0o7777:o} {os.path.abspath(os.fspath(path))}", path)
        return
    # Made new, as mkfifo makes it: a name that is taken is an error.
    os.close(_os_open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode | stat.S_IWRITE))
    try:
        open(_marker_stream(path), "xb").close()
    except OSError as error:
        os.unlink(path)
        raise OSError(errno.ENOTSUP, "this volume keeps no data streams, which a FIFO's marker needs", os.fspath(path)) from error
    if not mode & stat.S_IWRITE:
        os.chmod(path, stat.S_IREAD)


_asking = None


def _ask_launcher(channel, line, path):
    """One request to WinSwiftUI's launcher, and its answer: an error number, 0 for done."""
    global _asking
    import ctypes
    import threading
    from ctypes import wintypes
    if _asking is None:
        _asking = threading.Lock()
    try:
        requests, replies = (int(value) for value in channel.split(","))
    except ValueError:
        raise OSError(f"{_BROKER} does not name the launcher's channel: {channel!r}") from None
    kernel32 = _windows()
    data = (line + "\n").encode("utf-8")
    answer = b""
    with _asking:
        count = wintypes.DWORD()
        if not kernel32.WriteFile(requests, data, len(data), ctypes.byref(count), None) or count.value != len(data):
            raise ctypes.WinError(ctypes.get_last_error())
        byte = ctypes.create_string_buffer(1)
        while not answer.endswith(b"\n"):
            if not kernel32.ReadFile(replies, byte, 1, ctypes.byref(count), None) or count.value != 1:
                raise ctypes.WinError(ctypes.get_last_error())
            answer += byte.raw
    number = int(answer)
    if number:
        raise OSError(number, os.strerror(number), os.fspath(path))


def _open_fifo(path, flags):
    """The descriptor of a FIFO opened to read: the reading end of its pipe."""
    import ctypes
    import errno
    import msvcrt
    if flags & (os.O_WRONLY | os.O_RDWR):
        raise OSError(errno.ENOTSUP, "LAD's Windows runtime opens a FIFO to read only", os.fspath(path))
    with open(_marker_stream(path), "rb") as stream:
        name = stream.read(1024).decode("utf-8")
    if not name:
        raise OSError(errno.ENXIO, "this FIFO is only there: it has no pipe", os.fspath(path))
    handle = _windows().CreateFileW(name, _GENERIC_READ, 0, None, _OPEN_EXISTING, 0, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        code = ctypes.get_last_error()
        if code in (_ERROR_FILE_NOT_FOUND, _ERROR_PIPE_BUSY):
            # Its writer has gone, or another reader has the pipe. A Mac opens
            # the FIFO all the same, and a read finds it at its end.
            return _os_open("NUL", os.O_RDONLY)
        raise ctypes.WinError(code)
    return msvcrt.open_osfhandle(handle, os.O_RDONLY)


def _install_fifo_reading():
    """open and io.open, to read, open the pipe behind a FIFO's marker."""
    import builtins
    import io
    plain = builtins.open

    def fifo_open(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None, closefd=True, opener=None):
        stream = plain(file, mode, buffering, encoding, errors, newline, closefd, opener)
        if opener is not None or isinstance(file, int) or "r" not in mode or "+" in mode:
            return stream
        # A marker is an empty file: only then is the path looked at again.
        try:
            empty = os.fstat(stream.fileno()).st_size == 0
        except (OSError, ValueError):
            return stream
        if not empty or not is_fifo(file):
            return stream
        stream.close()
        return plain(_open_fifo(file, os.O_RDONLY), mode, buffering, encoding, errors, newline)

    fifo_open.__module__, fifo_open.__name__, fifo_open.__qualname__, fifo_open.__doc__ = "io", "open", "open", plain.__doc__
    builtins.open = io.open = fifo_open


def kill(pid, sig, /):
    """Kill a process with a signal: SIGKILL ends it at once, and so that it reads as killed."""
    if sig != SIGKILL:
        return _os_kill(pid, sig)
    import ctypes
    import errno
    from ctypes import wintypes
    kernel32 = _windows()
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(0x0001, False, pid)   # PROCESS_TERMINATE
    if not handle:
        # ERROR_ACCESS_DENIED: there, and not this process's to end. Anything else: no such process.
        if ctypes.get_last_error() == 5:
            raise PermissionError(errno.EPERM, "Operation not permitted")
        raise ProcessLookupError(errno.ESRCH, "No such process")
    try:
        if not kernel32.TerminateProcess(handle, 0xC0000000 | SIGKILL):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(handle)


def _open(path, flags, mode=0o777, *, dir_fd=None):
    flags &= ~O_NONBLOCK
    if dir_fd is not None:
        return _os_open(path, flags, mode, dir_fd=dir_fd)
    if not flags & (os.O_CREAT | os.O_TRUNC) and is_fifo(path):
        return _open_fifo(path, flags)
    return _os_open(path, flags, mode)


# MARK: 2. Crashes

def register(signum, file=None, all_threads=True, chain=False):
    """Register a handler for the signal signum: the stacks of a trap, which Windows reports as an exception."""
    import faulthandler
    if signum != SIGTRAP:
        raise RuntimeError(f"signal {signum} cannot be registered: Windows delivers no signals to a process")
    # The handler faulthandler.enable installs for Windows' exceptions writes
    # the stacks for a trap: that handler is all there is to see to.
    if not faulthandler.is_enabled():
        faulthandler.enable(**({} if file is None else {"file": file}), all_threads=all_threads)


def unregister(signum):
    """Unregister the handler of the signal signum: there was none of register's own."""
    return False


def refused_as_a_mac(error):
    """The error a Mac's sandbox raises where Windows refused access: `error` itself if it is not that refusal."""
    import errno
    if not isinstance(error, PermissionError):
        return error
    code = getattr(error, "winerror", None)
    if code != 5 and not (code is None and error.errno == errno.EACCES):
        return error
    # Without the fourth argument, Windows' own code: with it, even None, the text would name one.
    refused = PermissionError(errno.EPERM, "Operation not permitted", error.filename)
    if error.filename2 is not None:
        refused.filename2 = error.filename2
    return refused


def _install_refusals():
    """open, io.open and the os functions of lad_worker_paths' READING word a refusal as a Mac's sandbox does."""
    import builtins
    import functools
    import io
    import lad_worker_paths

    def worded(function):
        @functools.wraps(function)
        def call(*args, **kwargs):
            try:
                return function(*args, **kwargs)
            except PermissionError as error:
                refused = refused_as_a_mac(error)
                if refused is error:
                    raise
                raise refused from error
        return call

    builtins.open = io.open = worded(builtins.open)
    for table in (lad_worker_paths.READING, lad_worker_paths.READING_TWO):
        for module, names in table.items():
            for name in names:
                setattr(module, name, worded(getattr(module, name)))


def install(sandboxed=False):
    """Gives LAD's worker, the process this is called in, parts 1 and 2."""
    global _os_open, _os_kill
    import faulthandler
    import pathlib
    import signal

    _os_open, _os_kill = os.open, os.kill
    kill.__module__ = "os"
    signal.SIGKILL, os.kill = SIGKILL, kill
    _open.__module__, _open.__name__, _open.__qualname__, _open.__doc__ = "os", "open", "open", _os_open.__doc__
    mkfifo.__module__ = "os"
    os.open, os.mkfifo, os.O_NONBLOCK = _open, mkfifo, O_NONBLOCK

    def path_is_fifo(self):
        """Whether this path is a FIFO."""
        return is_fifo(self)

    path_is_fifo.__name__ = path_is_fifo.__qualname__ = "is_fifo"
    pathlib.Path.is_fifo = path_is_fifo

    signal.SIGTRAP = SIGTRAP
    faulthandler.register, faulthandler.unregister = register, unregister
    # An abort is to end the process as a fault does, not with status 3: see part 2 above.
    signal.signal(signal.SIGABRT, signal.SIG_IGN)
    try:
        import msvcrt
        msvcrt.SetErrorMode(msvcrt.SEM_FAILCRITICALERRORS | msvcrt.SEM_NOGPFAULTERRORBOX | msvcrt.SEM_NOOPENFILEERRORBOX)
    except (ImportError, AttributeError, OSError):
        pass
    _install_fifo_reading()
    # After os.open and open have become this module's: the wording is the outermost layer.
    if sandboxed:
        _install_refusals()


# MARK: 3. The deadline timer

_FOREVER = 2 ** 64 - 1


def _number(argument):
    """The number a ctypes value, or a plain one, holds; a null pointer is 0."""
    value = getattr(argument, "value", argument)
    return 0 if value is None else int(value)


class _Timers:
    """libdispatch's timer sources, as far as mesh_tools._exit_at uses them."""

    def __init__(self):
        import ctypes
        import threading
        self.lock = threading.Lock()
        self.sources = {}
        self.last = 0
        # What dispatch_source_create is told a timer is, and what the global queue is: the addresses of these.
        self.timer_type = ctypes.c_char(b"t")
        self.queue = ctypes.c_char(b"q")

    def source(self, token):
        try:
            return self.sources[_number(token)]
        except KeyError:
            raise ValueError("not a dispatch source this process made") from None

    def dispatch_get_global_queue(self, identifier, flags):
        import ctypes
        return ctypes.addressof(self.queue)

    def dispatch_source_create(self, kind, handle, mask, queue):
        import ctypes
        if _number(kind) != ctypes.addressof(self.timer_type):
            raise NotImplementedError("LAD's Windows runtime provides the timer source of libdispatch only")
        with self.lock:
            self.last += 1
            self.sources[self.last] = {"start": None, "handler": None, "timer": None}
            return self.last

    def dispatch_time(self, when, delta):
        if _number(when) != 0:
            raise NotImplementedError("LAD's Windows runtime provides dispatch_time from DISPATCH_TIME_NOW only")
        return (monotonic_ns() + _number(delta)) & _FOREVER

    def dispatch_source_set_timer(self, source, start, interval, leeway):
        if _number(interval) != _FOREVER:
            raise NotImplementedError("LAD's Windows runtime provides a timer that fires once only")
        self.source(source)["start"] = _number(start)

    def dispatch_source_set_event_handler_f(self, source, handler):
        self.source(source)["handler"] = _number(handler)

    def dispatch_resume(self, source):
        import ctypes
        from ctypes import wintypes
        entry = self.source(source)
        if entry["start"] is None or not entry["handler"]:
            raise ValueError("the timer has no time or no handler")
        with self.lock:
            if entry["timer"] is not None:
                return
            # The system counts the wait in milliseconds, from now.
            wait = max(0, (entry["start"] - monotonic_ns() + 999_999) // 1_000_000)
            timer = wintypes.HANDLE()
            # WT_EXECUTEONLYONCE. The system calls the handler on a thread of its own, with the timer's
            # parameter, null, as libdispatch calls it with the source's context.
            if not _windows().CreateTimerQueueTimer(ctypes.byref(timer), None, entry["handler"], None, min(wait, 0xFFFFFFFE), 0, 0x8):
                raise ctypes.WinError(ctypes.get_last_error())
            entry["timer"] = timer

    def dispatch_source_cancel(self, source):
        entry = self.source(source)
        with self.lock:
            timer, entry["timer"] = entry["timer"], None
        if timer is not None:
            # Without waiting for a handler that is running: it is ending the process.
            _windows().DeleteTimerQueueTimer(None, timer, None)


_system = None


def system_library(library):
    """Makes `library`, a ctypes.CDLL being made for None, the object part 3 describes."""
    global _system
    import ctypes
    if _system is None:
        timers = _Timers()
        runtime = ctypes.CDLL("ucrtbase")

        class System(ctypes.CDLL):
            _runtime = runtime

            def __getattr__(self, name):
                if name.startswith("dispatch_") and name in _Timers.__dict__:
                    method = getattr(timers, name)

                    # A function of its own, which takes restype and argtypes as a foreign function does.
                    def function(*arguments):
                        return method(*arguments)

                    function.__name__ = name
                elif name == "_exit":
                    function = runtime._exit
                else:
                    raise AttributeError(f"LAD's Windows runtime has no {name!r} in what stands for the process's own image")
                setattr(self, name, function)
                return function

        in_dll = type(ctypes.c_char).in_dll

        def timer_type(cls, library, name):
            if isinstance(library, System) and name == "_dispatch_source_type_timer":
                return timers.timer_type
            return in_dll(cls, library, name)

        ctypes.c_char.in_dll = classmethod(timer_type)
        _system = System
    library.__class__ = _system
    library._name, library._handle = None, _system._runtime._handle


# MARK: 4. The clock

_clock = None


def _awake_ns():
    """The time the machine has been awake since it started, as the system gives it, in nanoseconds."""
    import ctypes
    ticks = ctypes.c_ulonglong()
    _awake_ns.read(ctypes.byref(ticks))
    return ticks.value * 100


def _make_clock(python_ns):
    """monotonic_ns over Python's own clock `python_ns`, less what that is ahead of the system's by."""
    import ctypes
    import threading
    _awake_ns.read = ctypes.WinDLL("kernelbase").QueryUnbiasedInterruptTimePrecise
    _awake_ns.read.argtypes, _awake_ns.read.restype = [ctypes.POINTER(ctypes.c_ulonglong)], None
    # What Python's clock is ahead by, when that was last measured (by Python's clock), and the last value given.
    state = [python_ns() - _awake_ns(), python_ns(), 0]
    # One its own thread may take again: a collection can run an object's end in here, which may ask the time.
    lock = threading.RLock()

    def monotonic_ns():
        with lock:
            now = python_ns()
            if now - state[1] > 250_000_000:
                # The system's clock is read between two readings of Python's.
                # A thread that loses the processor between them measures
                # Python's clock as less ahead than it is, by as long as it
                # waited, and this clock would leap forward and, at the next
                # measure, back. Such a measure shows in its spread and is
                # dropped: the next call measures again.
                awake = _awake_ns()
                spread = python_ns() - now
                if spread <= 100_000:
                    ahead = now + spread // 2 - awake
                    # Less than a millisecond is the readings' own spread:
                    # taking it would let this clock step back. More is time
                    # spent asleep.
                    if abs(ahead - state[0]) > 1_000_000:
                        state[0] = ahead
                    state[1] = now
            # Never less than the last value given, whatever a measure did.
            state[2] = max(state[2], now - state[0])
            return state[2]

    return monotonic_ns


def clock(python_ns):
    """time.monotonic_ns for this runtime: the clock the app reads, made over Python's own, `python_ns`."""
    global _clock
    if _clock is None:
        _clock = _make_clock(python_ns)
    return _clock


def monotonic_ns():
    """The clock the app reads, which sitecustomize has made time.monotonic_ns."""
    import time
    return time.monotonic_ns()
