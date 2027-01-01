"""Makes this Python what LAD expects of the one in its macOS payload.

Python imports this file at every start, also under -I, because it is in the
payload's site-packages, which a venv made with --system-site-packages sees
too. It does five things, each small, and changes no file of the standard
library.

1. `python -m venv` makes <env>\\bin, not <env>\\Scripts.
   LAD's installer makes a venv and then uses <env>/bin/python. The venv module
   asks sysconfig's "venv" scheme where executables go, so that scheme's
   `scripts` entry is changed, and nothing else. Inside such a venv, sysconfig
   then also reports <env>\\bin, which is the truth.

2. Standard input, output and error are UTF-8.
   Python on macOS reads and writes them as UTF-8, and LAD's Swift side and the
   agents' MCP clients decode them so. Python 3.14 on Windows uses the ANSI code
   page for them when they are pipes or files. The default encoding of open()
   cannot be changed from here: for that, whoever starts the worker sets
   PYTHONUTF8=1 (see README.md).

3. LAD's agent server gets the macOS names it is written against.
   Engine/agent_server.py uses os.O_DIRECTORY, os.O_NOFOLLOW, os.O_CLOEXEC,
   os.O_NONBLOCK, select.kqueue and select.kevent, imports fcntl, and passes
   directory descriptors to os.open, os.replace and os.unlink. lad_agent_posix
   implements them for Windows. Three rules keep the rest of the runtime as
   Windows Python is:
     * The names exist only for code in a file named agent_server.py. Other
       code that asks whether Python has O_NOFOLLOW or kqueue (tempfile and
       selectors do) is told that it has not, which is what it is built for.
     * `import fcntl` works in that file alone. Other modules (pathlib, mailbox
       and xmlrpc.server among them) take it to mean that they are on POSIX.
       The import finder that answers comes last, so it is asked only for a
       module that nothing else has, and sys.modules never holds an fcntl.
     * os.open, os.replace and os.unlink go to lad_agent_posix only when given
       a directory descriptor or one of those flags, both of which Windows
       Python refuses. Every call it accepts today is passed on untouched.

4. In LAD's worker and agent server, a path is in the form each side reads.
   The app writes /C:/Users/... (a Mac app's form) where Python writes
   C:\\Users\\..., and compares the paths the worker reports with its own, as
   text. When the program being run is LAD's Engine/worker.py (a file of that
   name with LAD's script.sb beside it), lad_worker_paths makes str() and
   os.fspath() of a pathlib path use forward slashes, makes the worker's own
   JSON give a drive path in the app's form, /C:/..., and makes pathlib, open
   and the os file functions read that form, in which the app hands the
   worker paths inside JSON and a program may hold them. In LAD's agent
   server (Engine/agent_server.py, with agent-tools.json beside it) it does
   the reading, writes what the server returns to the agent in Windows' form,
   which the agent opens with its own tools, and what the server passes the
   app in the app's form. No other process is touched.

5. On request, a process says where it is stuck.
   With LAD_RUNTIME_DUMP_STACKS_AFTER=<seconds> in the environment, every
   Python of this runtime writes all its threads' stacks to standard error
   each time that many seconds pass while it is still running. It is for a
   hang that cannot be reproduced on demand; nothing sets it by default.

6. In a sandbox, a private folder is one the process can use.
   Since Python 3.13, os.mkdir(path, 0o700) on Windows gives the folder a
   protected access list of its own, for the owner, SYSTEM and Administrators
   (measured: D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)). A process
   in an AppContainer is let in only by an entry for its container or one of
   its capabilities, and a protected list inherits none from the folder it is
   made in, where the launch's capability may write. So LAD's worker, in
   WinSwiftUI's sandbox (an AppContainer), could not use the folders it makes
   in its output folder, tempfile.TemporaryDirectory(dir=output) among them:
   every build that validates its STEP failed with "Access is denied". In a
   process whose token is an AppContainer's (TokenIsAppContainer), and only
   there, os.mkdir with mode 0o700 makes the folder inherit its parent's list,
   as any other mode does on Windows. There the parent is the sandbox's private
   output folder, so the folder is as private as a Mac's 0o700 would be there.
   Outside a sandbox nothing changes.

7. LAD's worker gets the FIFOs and the crash reports it is written against.
   Engine/worker.py makes a FIFO as it starts a design's program (os.mkfifo),
   opens the app's to say that its copies are written (os.O_NONBLOCK,
   Path.is_fifo), and asks faulthandler for the stacks of a trap
   (faulthandler.register, signal.SIGTRAP). In LAD's worker (worker.py with
   LAD's script.sb beside it, as in 4), and in no other process,
   lad_engine_posix gives each its real behaviour: a FIFO is the marker file
   that WinSwiftUI's FIFOs are, made by the sandbox's launcher where the
   worker must not be able to remove it; a trap's stacks are written by the
   handler faulthandler has for Windows' exceptions; and an abort ends the
   process as a fault does, which the app reads as SIGABRT, where Windows' C
   runtime would have ended it with exit status 3.

8. LAD's mesh tools get their deadline timer.
   Engine/mesh_tools.py ends its process at a deadline with a timer of
   libdispatch's, reached through ctypes.CDLL(None), a Mac's own process
   image, because nothing written in Python can interrupt a native call. For
   code in a file named mesh_tools.py, and for nothing else, ctypes.CDLL(None)
   is an object with those libdispatch functions, kept by a timer of Windows'
   own (lad_engine_posix). ctypes is not imported for this: the change is
   made when something imports it.

9. time.monotonic() is the clock the app reads.
   The app hands the worker deadlines as readings of a Mac's CLOCK_UPTIME_RAW,
   which on a Mac is what time.monotonic() reads: the time the machine has
   been awake. On Windows Python's monotonic clock also counts the time
   asleep, and WinSwiftUI's CLOCK_UPTIME_RAW does not; they differ by all the
   sleep since the machine started. In every Python of this runtime
   time.monotonic() and time.monotonic_ns() read the clock the app reads
   (lad_engine_posix), so that a deadline means the same moment to both, and
   to LAD's engine tests and the workers they start.
"""
import os
import select
import sys
import sysconfig

# 1. The directory of a venv's executables.
sysconfig._INSTALL_SCHEMES["venv"] = {**sysconfig._INSTALL_SCHEMES["nt_venv"], "scripts": "{base}/bin"}

# 2. UTF-8 standard streams, unless whoever started Python chose an encoding. A console is UTF-8 already.
if not sys.flags.utf8_mode and (sys.flags.ignore_environment or "PYTHONIOENCODING" not in os.environ):
    for _stream in (sys.stdin, sys.stdout, sys.stderr):
        if _stream is not None and hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")

# 3. The agent server's names.
_POSIX_FLAGS = 0x03000000   # lad_agent_posix.O_DIRECTORY | O_NOFOLLOW; no flag of the C runtime uses these bits


def _is_agent_server(frame):
    return os.path.basename(frame.f_code.co_filename) == "agent_server.py"


def _for_agent_server(module, names):
    def __getattr__(name):
        if name in names and _is_agent_server(sys._getframe(1)):
            import lad_agent_posix
            return getattr(lad_agent_posix, name)
        raise AttributeError(f"module {module.__name__!r} has no attribute {name!r}")
    module.__getattr__ = __getattr__


_for_agent_server(os, {"O_DIRECTORY", "O_NOFOLLOW", "O_CLOEXEC", "O_NONBLOCK"})
_for_agent_server(select, {"kqueue", "kevent", "KQ_FILTER_READ", "KQ_FILTER_VNODE", "KQ_FILTER_PROC", "KQ_EV_ADD",
                           "KQ_EV_DELETE", "KQ_EV_ONESHOT", "KQ_EV_CLEAR", "KQ_EV_EOF", "KQ_NOTE_WRITE", "KQ_NOTE_EXIT"})


class _AgentServerFcntl:
    """The import finder, and loader, of the agent server's fcntl."""
    @staticmethod
    def find_spec(name, path=None, target=None):
        if name != "fcntl":
            return None
        importer = sys._getframe(1)
        while importer and importer.f_code.co_filename.startswith("<frozen importlib"):
            importer = importer.f_back
        if not importer or not _is_agent_server(importer):
            return None
        from importlib.machinery import ModuleSpec
        # The import system enters a module in sys.modules under its spec's name, not the one it was asked for.
        return ModuleSpec("lad_agent_posix.fcntl", _AgentServerFcntl)

    @staticmethod
    def create_module(spec):
        import lad_agent_posix
        return lad_agent_posix.fcntl

    @staticmethod
    def exec_module(module):
        pass


sys.meta_path.append(_AgentServerFcntl)

_open, _replace, _unlink = os.open, os.replace, os.unlink


def open(path, flags, mode=0o777, *, dir_fd=None):
    if dir_fd is None and not flags & _POSIX_FLAGS:
        return _open(path, flags, mode)
    import lad_agent_posix
    return lad_agent_posix.open(path, flags, mode, dir_fd=dir_fd)


def replace(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
    if src_dir_fd is None and dst_dir_fd is None:
        return _replace(src, dst)
    import lad_agent_posix
    return lad_agent_posix.replace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)


def unlink(path, *, dir_fd=None):
    if dir_fd is None:
        return _unlink(path)
    import lad_agent_posix
    return lad_agent_posix.unlink(path, dir_fd=dir_fd)


for _function, _original in ((open, _open), (replace, _replace), (unlink, _unlink)):
    _function.__module__, _function.__qualname__, _function.__doc__ = "os", _function.__name__, _original.__doc__
os.open, os.replace, os.unlink = open, replace, unlink
del open, replace, unlink

# 4. The app's form of a path, in LAD's worker and agent server. sys.argv[0] is the program as it was named on the command line.
_program = sys.argv[0] if getattr(sys, "argv", None) else ""
_beside = os.path.dirname(os.path.abspath(_program)) if _program else ""
if os.path.basename(_program) == "worker.py" and os.path.isfile(os.path.join(_beside, "script.sb")):
    import lad_worker_paths
    lad_worker_paths.install(_program)
elif os.path.basename(_program) == "agent_server.py" and os.path.isfile(os.path.join(_beside, "agent-tools.json")):
    import lad_worker_paths
    lad_worker_paths.install_agent_server(_program)

# 5. Stacks on a timer, when asked.
_seconds = os.environ.get("LAD_RUNTIME_DUMP_STACKS_AFTER", "")
if _seconds.isdigit() and int(_seconds) and sys.stderr is not None:
    import faulthandler
    try:
        faulthandler.dump_traceback_later(int(_seconds), repeat=True)
    except (OSError, ValueError, RuntimeError):
        pass   # standard error is not a real file here; there is nowhere to write


# 6. In an AppContainer, a folder asked for with mode 0o700 inherits its parent's access list.
def _in_app_container():
    # Windows gives a process in an AppContainer that container's folder as
    # LOCALAPPDATA; only then is the token asked, so that no other process loads ctypes.
    if not os.environ.get("LOCALAPPDATA", "").lower().rstrip("\\/").endswith(("\\ac", "/ac")):
        return False
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                                 ctypes.POINTER(wintypes.DWORD)]
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):   # TOKEN_QUERY
            return False
        try:
            value, size = wintypes.DWORD(), wintypes.DWORD()
            # TokenIsAppContainer is 29.
            if not advapi32.GetTokenInformation(token, 29, ctypes.byref(value), ctypes.sizeof(value), ctypes.byref(size)):
                return False
            return value.value != 0
        finally:
            kernel32.CloseHandle(token)
    except (OSError, AttributeError):
        return False


if _in_app_container():
    _make_directory = os.mkdir

    def mkdir(path, mode=0o777, *, dir_fd=None):
        # Any mode but 0o700 leaves Windows' inheritance as it is; 0o777 is os.mkdir's own default.
        return _make_directory(path, 0o777 if mode == 0o700 else mode, dir_fd=dir_fd)

    mkdir.__module__, mkdir.__qualname__, mkdir.__doc__ = "os", "mkdir", _make_directory.__doc__
    os.mkdir = mkdir
    del mkdir


# 7. FIFOs and crash reports, in LAD's worker. sys.argv[0] is the program as it was named on the command line.
_program = sys.argv[0] if getattr(sys, "argv", None) else ""
if os.path.basename(_program) == "worker.py" and os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(_program)), "script.sb")):
    import lad_engine_posix
    lad_engine_posix.install(sandboxed=_in_app_container())


# 8. ctypes.CDLL(None), for code in a file named mesh_tools.py, once something imports ctypes.
class _MeshToolsSystemLibrary:
    """The import finder that sees ctypes imported, once, and changes CDLL's initialiser then."""

    @staticmethod
    def find_spec(name, path=None, target=None):
        if name != "ctypes":
            return None
        sys.meta_path.remove(_MeshToolsSystemLibrary)
        import importlib.util
        spec = importlib.util.find_spec("ctypes")
        if spec is None or spec.loader is None:
            return spec
        loader = spec.loader

        class Loader:
            def create_module(self, spec):
                return loader.create_module(spec)

            def exec_module(self, module):
                # The module is the real loader's again before it runs.
                module.__spec__.loader = loader
                module.__loader__ = loader
                loader.exec_module(module)
                _MeshToolsSystemLibrary.change(module)

        spec.loader = Loader()
        return spec

    @staticmethod
    def change(ctypes):
        initialise = ctypes.CDLL.__init__

        def __init__(self, name, *arguments, **options):
            if (name is None and type(self) is ctypes.CDLL
                    and os.path.basename(sys._getframe(1).f_code.co_filename) == "mesh_tools.py"):
                import lad_engine_posix
                lad_engine_posix.system_library(self)
            else:
                initialise(self, name, *arguments, **options)

        __init__.__qualname__, __init__.__doc__ = initialise.__qualname__, initialise.__doc__
        ctypes.CDLL.__init__ = __init__


if "ctypes" in sys.modules:
    _MeshToolsSystemLibrary.change(sys.modules["ctypes"])
else:
    sys.meta_path.insert(0, _MeshToolsSystemLibrary)


# 9. The clock the app reads.
import time as _time

_python_monotonic_ns = _time.monotonic_ns
_app_clock = None


def _monotonic_ns():
    global _app_clock
    if _app_clock is None:
        try:
            import lad_engine_posix
            _app_clock = lad_engine_posix.clock(_python_monotonic_ns)
        except Exception:
            # Too late in the interpreter's life to import: Python's own clock serves what is left of it.
            _app_clock = _python_monotonic_ns
    return _app_clock()


def _monotonic():
    return _monotonic_ns() / 1e9


for _function, _original in ((_monotonic, _time.monotonic), (_monotonic_ns, _time.monotonic_ns)):
    _function.__module__, _function.__doc__ = "time", _original.__doc__
    _function.__name__ = _function.__qualname__ = _original.__name__
_time.monotonic, _time.monotonic_ns = _monotonic, _monotonic_ns
