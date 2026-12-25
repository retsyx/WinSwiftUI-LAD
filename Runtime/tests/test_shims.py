"""What the payload's shims promise, checked on a built and installed runtime.

    <runtime>\\python\\bin\\python3.exe -I -B -m unittest discover -s Apps\\LAD\\Runtime\\tests -v

LAD's own engine tests cover the agent server's use of the shims; these cover
what those do not: that the rest of the runtime does not see the macOS names,
what happens to links, the locks the agent server shares with the app and what
it waits for, the file size limit, which process writes paths in Foundation's
form and that nothing else about pathlib changes there, and the stack dumps on
a timer.
"""
import _winapi
import ctypes
import errno
import importlib.util
import json
import os
from pathlib import Path
import select
import selectors
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

# The macOS names exist only for code in a file called agent_server.py, so the
# tests reach them through one.
AGENT_SERVER = textwrap.dedent("""
    import fcntl, os, select
    def names():
        return {"O_DIRECTORY": os.O_DIRECTORY, "O_NOFOLLOW": os.O_NOFOLLOW, "O_CLOEXEC": os.O_CLOEXEC,
                "O_NONBLOCK": os.O_NONBLOCK, "kqueue": select.kqueue, "kevent": select.kevent,
                "fcntl": fcntl, "READ": select.KQ_FILTER_READ,
                "VNODE": select.KQ_FILTER_VNODE, "PROC": select.KQ_FILTER_PROC, "ADD": select.KQ_EV_ADD,
                "CLEAR": select.KQ_EV_CLEAR, "ONESHOT": select.KQ_EV_ONESHOT, "WRITE": select.KQ_NOTE_WRITE,
                "EXIT": select.KQ_NOTE_EXIT}
""")
FUNLOCK = 0x100   # NOTE_FUNLOCK; Python's select has no name for it

# Holds a lock through the general way in, as another process would: path, LOCK_ operation.
HOLDER = textwrap.dedent("""
    import os, sys, lad_agent_posix as posix
    descriptor = posix.open(sys.argv[1], os.O_RDONLY)
    posix.flock(descriptor, int(sys.argv[2]))
    print("held", flush=True)
    sys.stdin.read()
""")


def clean_environment(**extra):
    # The least a child of LAD has. CadQuery cannot be imported without a home directory.
    return {"SystemRoot": os.environ["SystemRoot"], "USERPROFILE": tempfile.gettempdir(), **extra}


class ShimTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name).resolve()
        (self.folder / "agent_server.py").write_text(AGENT_SERVER)
        spec = importlib.util.spec_from_file_location("lad_shim_probe", self.folder / "agent_server.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.posix = module.names()
        self.directory_flags = os.O_RDONLY | self.posix["O_DIRECTORY"] | self.posix["O_NOFOLLOW"] | self.posix["O_CLOEXEC"]

    def directory(self, path):
        descriptor = os.open(path, self.directory_flags)
        self.addCleanup(os.close, descriptor)
        return descriptor

    def test_venv_puts_executables_in_bin_with_lads_own_command(self):
        subprocess.run([sys._base_executable, "-I", "-B", "-m", "venv", "--copies", "--system-site-packages",
                        "--without-pip", str(self.folder / "venv")], check=True, env=clean_environment())
        self.assertTrue((self.folder / "venv/bin/python.exe").is_file())
        self.assertFalse((self.folder / "venv/Scripts").exists())
        inside = subprocess.run([str(self.folder / "venv/bin/python.exe"), "-I", "-c",
                                 "import sys, sysconfig, cadquery; print(sys.prefix); print(sysconfig.get_path('scripts'))"],
                                check=True, capture_output=True, text=True, env=clean_environment())
        self.assertEqual(inside.stdout.split(), [str(self.folder / "venv"), str(self.folder / "venv/bin")])

    def test_standard_streams_are_utf8_without_being_asked(self):
        echo = subprocess.run([sys.executable, "-I", "-c", "import sys; print(sys.stdin.read() + '≤', end='')"],
                              input="Ø×".encode(), capture_output=True, env=clean_environment(), check=True)
        self.assertEqual(echo.stdout.decode("utf-8"), "Ø×≤")

    def test_the_rest_of_the_runtime_does_not_see_the_macos_names(self):
        for module, name in [(os, "O_DIRECTORY"), (os, "O_NOFOLLOW"), (os, "O_CLOEXEC"), (os, "O_NONBLOCK"),
                             (select, "kqueue"), (select, "kevent"), (select, "KQ_FILTER_VNODE"), (select, "KQ_FILTER_READ")]:
            self.assertFalse(hasattr(module, name), name)
        self.assertIs(selectors.DefaultSelector, selectors.SelectSelector)
        self.assertNotIn(os.open, os.supports_dir_fd)
        # Calls that Windows Python accepts go where they always went.
        path = self.folder / "plain.txt"
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_BINARY)
        os.write(descriptor, b"plain")
        os.close(descriptor)
        os.replace(path, self.folder / "moved.txt")
        os.unlink(self.folder / "moved.txt")
        self.assertEqual(sorted(os.listdir(self.folder)), ["agent_server.py"])
        with self.assertRaises(FileNotFoundError):
            os.unlink(self.folder / "moved.txt")

    def test_fcntl_is_the_agent_servers_alone(self):
        # The payload's modules that ask for it, imported from the agent server itself, and after it has its own.
        (self.folder / "agent_server.py").write_text(textwrap.dedent("""
            import fcntl
            import fcntl as again, mailbox, pathlib._os, subprocess, xmlrpc.server
            assert fcntl is again and fcntl.flock and fcntl.LOCK_SH | fcntl.LOCK_NB == 5
        """))
        subprocess.run([sys.executable, "-I", "-c", textwrap.dedent("""
            import importlib, importlib.util, sys
            sys.path.insert(0, sys.argv[1])
            import agent_server
            for module in (agent_server.mailbox, agent_server.pathlib._os, agent_server.subprocess, agent_server.xmlrpc.server):
                assert module.fcntl is None, module
            assert "fcntl" not in sys.modules and importlib.util.find_spec("fcntl") is None
            for attempt in (lambda: __import__("fcntl"), lambda: importlib.import_module("fcntl")):
                try:
                    attempt()
                except ModuleNotFoundError as error:
                    assert str(error) == "No module named 'fcntl'"
                else:
                    raise AssertionError("fcntl was imported")
        """), str(self.folder)], check=True, env=clean_environment())

    def locked(self, path, operation):
        """Another process that holds a lock on `path` until it is killed or its input ends."""
        holder = subprocess.Popen([sys.executable, "-I", "-c", HOLDER, str(path), str(operation)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, env=clean_environment())
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.communicate)
        self.assertEqual(holder.stdout.readline().strip(), b"held")
        return holder

    def end(self, holder):
        # The interpreter behind a venv's redirector may outlive it by a moment.
        holder.kill()
        holder.wait()

    def eventually(self, attempt):
        deadline = time.monotonic() + 10
        while True:
            try:
                return attempt()
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.01)

    def test_locks_exclude_one_another_and_end_with_their_holder(self):
        flock, SH, EX, NB, UN = (getattr(self.posix["fcntl"], name) for name in ("flock", "LOCK_SH", "LOCK_EX", "LOCK_NB", "LOCK_UN"))
        (self.folder / "file").write_bytes(b"data")
        (self.folder / "directory").mkdir()
        for name in ("file", "directory"):
            with self.subTest(name=name):
                path = self.folder / name
                flags = self.directory_flags if path.is_dir() else os.O_RDONLY | self.posix["O_NOFOLLOW"]
                one, two = os.open(path, flags), os.open(path, flags)
                self.addCleanup(os.close, one)
                self.addCleanup(os.close, two)
                flock(one, EX)
                flock(one, EX | NB)   # held already
                for kind in (SH, EX):
                    with self.assertRaises(BlockingIOError):
                        flock(two, kind | NB)
                flock(one, SH)
                flock(two, SH | NB)
                with self.assertRaises(BlockingIOError):
                    flock(two, EX | NB)
                flock(two, UN)   # what the refused change left, if anything
                flock(two, UN)
                flock(one, UN)
                flock(two, EX | NB)
                flock(two, UN)
                for kind, others in ((EX, (SH, EX)), (SH, (EX,))):
                    holder = self.locked(path, kind)
                    for other in others:
                        with self.assertRaises(BlockingIOError):
                            flock(one, other | NB)
                    self.end(holder)
                    self.eventually(lambda: flock(one, others[0] | NB))
                    flock(one, UN)
                holder = self.locked(path, EX)
                holder.stdin.close()
                flock(one, EX)   # waits for the holder to end
                flock(one, UN)
        with self.assertRaises(OSError):
            flock(one, SH | EX)

    def test_a_files_lock_ends_with_its_descriptor_and_follows_the_file(self):
        fcntl = self.posix["fcntl"]
        root = self.directory(self.folder)
        # As the agent server hands over a request: renamed while it is open and locked.
        request = os.open("a.tmp", os.O_WRONLY | os.O_CREAT | os.O_EXCL | self.posix["O_NOFOLLOW"], 0o600, dir_fd=root)
        with os.fdopen(request, "wb") as stream:
            fcntl.flock(request, fcntl.LOCK_EX)
            stream.write(b"{}")
            stream.flush()
            os.replace("a.tmp", "a.json", src_dir_fd=root, dst_dir_fd=root)
            with open(self.folder / "a.json", "rb") as reader:
                self.assertEqual(reader.read(), b"{}")
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(reader, fcntl.LOCK_SH | fcntl.LOCK_NB)
        with open(self.folder / "a.json", "rb") as reader:
            fcntl.flock(reader, fcntl.LOCK_SH | fcntl.LOCK_NB)

    def test_a_lock_left_with_a_child_counts_by_its_marker(self):
        # WinSwiftUI's flock marks a lock with an event of this name, which a child it gives the lock to holds alone
        # once its parent has gone. On a directory the marker is the lock.
        fcntl = self.posix["fcntl"]
        create = ctypes.WinDLL("kernel32").CreateEventW
        create.restype = ctypes.c_void_p
        for name in ("file", "directory"):
            with self.subTest(name=name):
                path = self.folder / name
                path.mkdir() if name == "directory" else path.write_bytes(b"")
                descriptor = os.open(path, self.directory_flags if name == "directory" else os.O_RDONLY | self.posix["O_NOFOLLOW"])
                self.addCleanup(os.close, descriptor)
                identity = os.stat(path)
                stem = f"Global\\WSU.flock.{identity.st_dev:x}.{identity.st_ino:032x}"
                for kind, refused, granted in ((".shared", fcntl.LOCK_EX, fcntl.LOCK_SH), (".exclusive", fcntl.LOCK_SH, None)):
                    marker = create(None, True, False, stem + kind)
                    self.assertTrue(marker)
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(descriptor, refused | fcntl.LOCK_NB)
                    if granted:
                        fcntl.flock(descriptor, granted | fcntl.LOCK_NB)
                        fcntl.flock(descriptor, fcntl.LOCK_UN)
                    _winapi.CloseHandle(marker)
                    fcntl.flock(descriptor, refused | fcntl.LOCK_NB)
                    fcntl.flock(descriptor, fcntl.LOCK_UN)

    def test_directory_descriptors_open_create_rename_and_remove(self):
        root = self.directory(self.folder)
        self.assertTrue(stat.S_ISDIR(os.fstat(root).st_mode))
        os.mkdir(self.folder / "inner")
        inner = self.directory_flags and os.open("inner", self.directory_flags, dir_fd=root)
        self.addCleanup(os.close, inner)
        created = os.open("new.tmp", os.O_WRONLY | os.O_CREAT | os.O_EXCL | self.posix["O_NOFOLLOW"], 0o600, dir_fd=inner)
        with os.fdopen(created, "wb") as stream:
            stream.write(b"\r\nbytes\x1a stay as written")
        with self.assertRaises(FileExistsError):
            os.open("new.tmp", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=inner)
        os.replace("new.tmp", "new.json", src_dir_fd=inner, dst_dir_fd=inner)
        os.replace("new.json", "moved.json", src_dir_fd=inner, dst_dir_fd=root)
        self.assertEqual(os.listdir(self.folder / "inner"), [])
        opened = os.open("moved.json", os.O_RDONLY | self.posix["O_NOFOLLOW"] | self.posix["O_NONBLOCK"], dir_fd=root)
        with os.fdopen(opened, "rb") as stream:
            info = os.fstat(stream.fileno())
            self.assertTrue(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
            self.assertEqual(stream.read(), b"\r\nbytes\x1a stay as written")
        os.link(self.folder / "moved.json", self.folder / "second-name.json")
        opened = os.open("moved.json", os.O_RDONLY, dir_fd=root)
        self.assertEqual(os.fstat(opened).st_nlink, 2)
        os.close(opened)
        os.unlink("moved.json", dir_fd=root)
        with self.assertRaises(FileNotFoundError):
            os.unlink("moved.json", dir_fd=root)
        with self.assertRaises(FileNotFoundError):
            os.open("moved.json", os.O_RDONLY, dir_fd=root)
        with self.assertRaises(OSError):
            os.open("second-name.json", self.directory_flags, dir_fd=root)   # not a directory

    def test_links_are_refused_not_followed(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (Path(outside.name) / "secret.txt").write_text("outside the workspace")
        # A junction needs no privilege to make, and redirects a directory as a symbolic link does.
        _winapi.CreateJunction(outside.name, str(self.folder / "junction"))
        root = self.directory(self.folder)
        with self.assertRaises(OSError) as refused:
            os.open("junction", self.directory_flags, dir_fd=root)
        self.assertEqual(refused.exception.errno, errno.ELOOP)
        with self.assertRaises(OSError):
            os.open(self.folder / "junction", self.directory_flags)
        try:
            os.symlink(Path(outside.name) / "secret.txt", self.folder / "link.txt")
        except OSError:
            self.skipTest("This account may not create symbolic links; the junction case ran.")
        with self.assertRaises(OSError) as refused:
            os.open("link.txt", os.O_RDONLY | self.posix["O_NOFOLLOW"], dir_fd=root)
        self.assertEqual(refused.exception.errno, errno.ELOOP)
        # Removing and renaming act on the link, never on what it names.
        os.replace("link.txt", "renamed.txt", src_dir_fd=root, dst_dir_fd=root)
        os.unlink("renamed.txt", dir_fd=root)
        self.assertEqual((Path(outside.name) / "secret.txt").read_text(), "outside the workspace")

    def test_kqueue_reports_a_changed_directory_and_an_exited_process(self):
        kevent = self.posix["kevent"]
        os.mkdir(self.folder / "responses")
        watched = self.directory(self.folder / "responses")
        queue = self.posix["kqueue"]()
        self.addCleanup(queue.close)
        queue.control([kevent(watched, filter=self.posix["VNODE"], flags=self.posix["ADD"] | self.posix["CLEAR"],
                              fflags=self.posix["WRITE"])], 0, 0)
        started = time.monotonic()
        self.assertEqual(queue.control(None, 3, 0.3), [])
        self.assertGreaterEqual(time.monotonic() - started, 0.25)
        (self.folder / "responses/answer.tmp").write_text("{}")
        self.assertEqual([(event.ident, event.filter) for event in queue.control(None, 3, 5)], [(watched, self.posix["VNODE"])])
        (self.folder / "responses/answer.tmp").replace(self.folder / "responses/answer.json")
        self.assertEqual(len(queue.control(None, 3, 5)), 1)
        self.assertEqual(queue.control(None, 3, 0.05), [])

        child = subprocess.Popen([sys.executable, "-I", "-c", "input()"], stdin=subprocess.PIPE, env=clean_environment())
        queue.control([kevent(child.pid, filter=self.posix["PROC"], flags=self.posix["ADD"] | self.posix["ONESHOT"],
                              fflags=self.posix["EXIT"])], 0, 0)
        self.assertEqual(queue.control(None, 3, 0.2), [])
        child.communicate(b"\n")
        self.assertEqual([event.filter for event in queue.control(None, 3, 10)], [self.posix["PROC"]])
        with self.assertRaises(ProcessLookupError):
            queue.control([kevent(child.pid, filter=self.posix["PROC"], flags=self.posix["ADD"], fflags=self.posix["EXIT"])], 0, 0)
        with self.assertRaises(NotImplementedError):
            queue.control([kevent(watched, filter=-1, flags=self.posix["ADD"])], 0, 0)

    def test_kqueue_reports_a_lock_let_go_of(self):
        fcntl, kevent = self.posix["fcntl"], self.posix["kevent"]
        os.mkdir(self.folder / "bridge")
        watched, other = self.directory(self.folder / "bridge"), self.directory(self.folder / "bridge")
        for kind in (fcntl.LOCK_EX, fcntl.LOCK_SH):
            for ending in ("unlocked", "killed"):
                with self.subTest(kind=kind, ending=ending):
                    if ending == "killed":
                        holder = self.locked(self.folder / "bridge", kind)
                    else:
                        fcntl.flock(other, kind)
                    queue = self.posix["kqueue"]()
                    self.addCleanup(queue.close)
                    queue.control([kevent(watched, filter=self.posix["VNODE"], flags=self.posix["ADD"] | self.posix["CLEAR"],
                                          fflags=self.posix["WRITE"] | FUNLOCK)], 0, 0)
                    self.assertEqual(queue.control(None, 4, 0.7), [])
                    # A change in the folder is told at once, and apart.
                    (self.folder / "bridge" / f"{kind}-{ending}").write_text("")
                    self.assertEqual([event.fflags for event in queue.control(None, 4)], [self.posix["WRITE"]])
                    if ending == "killed":
                        self.end(holder)
                    else:
                        fcntl.flock(other, fcntl.LOCK_UN)
                    started = time.monotonic()
                    self.assertEqual([event.fflags for event in queue.control(None, 4)], [FUNLOCK])
                    self.assertLess(time.monotonic() - started, 2)
                    self.assertEqual(queue.control(None, 4, 0.7), [])
        with self.assertRaises(NotImplementedError):   # a file's lock is not watched
            descriptor = os.open(self.folder / "agent_server.py", os.O_RDONLY)
            self.addCleanup(os.close, descriptor)
            queue.control([kevent(descriptor, filter=self.posix["VNODE"], flags=self.posix["ADD"], fflags=FUNLOCK)], 0, 0)

    def reading(self, body):
        """A process that watches its standard input, a pipe, and does what `body` says."""
        (self.folder / "agent_server.py").write_text(textwrap.dedent("""
            import os, select, sys
            queue = select.kqueue()
            queue.control([select.kevent(sys.stdin.fileno(), filter=select.KQ_FILTER_READ, flags=select.KQ_EV_ADD)], 0, 0)
            def say(*values):
                print(*values, flush=True)
        """) + textwrap.dedent(body))
        child = subprocess.Popen([sys.executable, "-I", str(self.folder / "agent_server.py")], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, env=clean_environment(), bufsize=0)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.addCleanup(child.stdin.close)
        return child

    def test_kqueue_reports_what_a_pipe_holds_and_leaves_it_there(self):
        child = self.reading("""
            say("ready", queue.control(None, 4, 0.2))
            data = b""
            while True:
                event, = queue.control(None, 4)
                again, = queue.control(None, 4)   # level-triggered: what is not read is told again
                assert event.filter == again.filter == select.KQ_FILTER_READ and event.data == again.data
                ended = bool(event.flags & select.KQ_EV_EOF)
                read = os.read(0, 3)
                assert len(read) == min(event.data, 3) and ended == (not read)
                if not read:
                    break
                data += read
                say(len(data))
            say(data)
            say(os.read(0, 3), len(queue.control(None, 4)))
        """)
        self.assertEqual(child.stdout.readline().split(), [b"ready", b"[]"])
        # Bytes that a text-mode read would change or stop at, one write at a time and then many.
        child.stdin.write(b"\r\n")
        self.assertEqual(child.stdout.readline().split(), [b"2"])
        child.stdin.write(b"\x1a\x00")
        self.assertEqual(child.stdout.readline().split(), [b"4"])
        child.stdin.write(b"abcdefgh")
        child.stdin.close()
        self.assertEqual([child.stdout.readline().strip() for _ in range(3)], [b"7", b"10", b"12"])
        self.assertEqual(child.stdout.readline().strip(), repr(b"\r\n\x1a\x00abcdefgh").encode())
        self.assertEqual(child.stdout.readline().strip(), b"b'' 1")
        self.assertEqual(child.wait(10), 0)

    def test_nothing_is_lost_between_waiting_for_a_pipe_and_reading_it_blocking(self):
        # The agent server waits with kqueue during a call and with os.read between calls, on the same pipe.
        child = self.reading("""
            import hashlib
            whole, count, turn = hashlib.sha256(), 0, 0
            say("ready")
            while True:
                turn += 1
                if turn % 3:
                    queue.control(None, 4, 0 if turn % 3 == 1 else None)   # leaves its own read out, or waits
                read = os.read(0, 65536)
                if not read:
                    break
                whole.update(read)
                count += len(read)
            say(count, whole.hexdigest())
        """)
        self.assertEqual(child.stdout.readline().strip(), b"ready")
        import hashlib
        expected, count = hashlib.sha256(), 0
        for index in range(400):
            block = bytes((index + offset) % 256 for offset in range(1 + index * 37 % 9000))
            child.stdin.write(block)
            expected.update(block)
            count += len(block)
            if index % 10 == 0:
                time.sleep(0.005)   # long enough for the other side to be waiting
        child.stdin.close()
        self.assertEqual(child.stdout.readline().split(), [str(count).encode(), expected.hexdigest().encode()])
        self.assertEqual(child.wait(10), 0)

    def test_a_process_ends_while_its_pipe_is_watched(self):
        child = self.reading("""
            say("ready", queue.control(None, 4, 0.1))
        """)
        self.assertEqual(child.stdout.readline().split(), [b"ready", b"[]"])
        self.assertEqual(child.wait(10), 0)   # its input is still open

    def test_file_size_limit_keeps_setrlimits_rules(self):
        code = textwrap.dedent("""
            import resource
            assert resource.getrlimit(resource.RLIMIT_FSIZE) == (resource.RLIM_INFINITY, resource.RLIM_INFINITY)
            resource.setrlimit(resource.RLIMIT_FSIZE, (96_000_000, 96_000_000))
            resource.setrlimit(resource.RLIMIT_FSIZE, (1_000, 2_000))
            for limits in [(3_000, 2_000), (1_000, 96_000_000), (1_000, resource.RLIM_INFINITY), (1,), "ab"]:
                try:
                    resource.setrlimit(resource.RLIMIT_FSIZE, limits)
                except ValueError:
                    continue
                raise AssertionError(limits)
            assert resource.getrlimit(resource.RLIMIT_FSIZE) == (1_000, 2_000)
            for use in [lambda: resource.getrlimit(7), lambda: resource.setrlimit(7, (1, 1))]:
                try:
                    use()
                except ValueError:
                    continue
                raise AssertionError("another resource was accepted")
            try:
                resource.RLIMIT_NOFILE
            except AttributeError as error:
                assert "RLIMIT_NOFILE" in str(error)
            else:
                raise AssertionError("a limit this runtime does not have was offered")
        """)
        subprocess.run([sys.executable, "-I", "-c", code], check=True, env=clean_environment())

    def test_a_file_past_the_limit_ends_the_process(self):
        output = self.folder / "output"
        output.mkdir()
        (output / "input.step").write_bytes(b"0" * 3_000_000)   # there before the limit: may stay
        code = textwrap.dedent("""
            import os, resource, sys, time
            resource.setrlimit(resource.RLIMIT_FSIZE, (1_000_000, 1_000_000))
            folder = os.environ["LAD_MODEL_OUTPUT"]
            with open(os.path.join(folder, "small.bin"), "wb") as stream:
                stream.write(b"0" * 1_000_000)
            time.sleep(1)
            print("at the limit", flush=True)
            with open(os.path.join(folder, sys.argv[1]), "ab") as stream:
                stream.write(b"0" * 1_000_001)
                stream.flush()
                time.sleep(30)
            print("never reached", flush=True)
        """)
        for name in ("large.bin", "input.step"):
            with self.subTest(grown=name):
                started = time.monotonic()
                ended = subprocess.run([sys.executable, "-I", "-c", code, name], capture_output=True, timeout=60,
                                       env=clean_environment(LAD_MODEL_OUTPUT=str(output)))
                self.assertEqual(ended.returncode, 153, ended.stderr)
                self.assertEqual(ended.stdout.split(), [b"at", b"the", b"limit"])
                self.assertIn(b"past the 1000000-byte limit", ended.stderr)
                self.assertLess(time.monotonic() - started, 10)
        # Standard error itself is a file LAD gives the worker; it is bounded too.
        log = self.folder / "stderr.log"
        flood = "import resource, sys\nresource.setrlimit(resource.RLIMIT_FSIZE, (1_000_000, 1_000_000))\nwhile True: print('x' * 1000, file=sys.stderr)"
        with open(log, "wb") as stream:
            ended = subprocess.run([sys.executable, "-I", "-c", flood], stderr=stream, timeout=60, env=clean_environment())
        self.assertEqual(ended.returncode, 153)
        self.assertLess(log.stat().st_size, 200_000_000)


# Pathlib's answers, printed as JSON: [label, compared as path text?, value].
# Run once as Windows Python is and once with lad_worker_paths installed.
PATHLIB_BATTERY = textwrap.dedent(r"""
    import json, os, pathlib, shutil, subprocess, sys, tempfile
    if sys.argv[1] == "on":
        import lad_worker_paths
        lad_worker_paths.install()
    W, P = pathlib.PureWindowsPath, pathlib.Path
    results = []

    def record(label, compute, text=False):
        try:
            value = compute()
        except Exception as error:
            value = "raises " + type(error).__name__
        results.append([label, text, value])

    samples = ["C:\\Users\\Me\\model.tar.gz", "C:/Users/Me/dir/", "c:\\users\\me\\Model.brep", "relative\\a\\b.txt",
               "relative/a/b.txt", "\\\\server\\share\\x\\y.step", "//server/share/x/y.step", "C:\\", "C:", "\\Users\\x",
               "\\\\.\\pipe\\lad-start-1", "\\\\?\\C:\\very\\long\\name.brep", "..\\up\\.\\here", "", "."]
    for s in samples:
        p = W(s)
        other = W(s.replace("\\", "/"))
        record(s + " str", lambda: str(p), True)
        record(s + " fspath", lambda: os.fspath(p), True)
        record(s + " repr", lambda: repr(p), True)
        record(s + " bytes", lambda: bytes(P(s)).decode(), True)
        record(s + " parts", lambda: list(p.parts))
        record(s + " drive root anchor", lambda: [p.drive, p.root, p.anchor])
        record(s + " name stem suffix", lambda: [p.name, p.stem, p.suffix, p.suffixes])
        record(s + " parent", lambda: str(p.parent), True)
        record(s + " parents", lambda: [str(x) for x in p.parents], True)
        record(s + " absolute", lambda: p.is_absolute())
        record(s + " as_posix", lambda: p.as_posix())
        record(s + " as_uri", lambda: P(s).as_uri())
        record(s + " join", lambda: str(p / "child" / "leaf.brep"), True)
        record(s + " join absolute", lambda: str(p / "D:\\other"), True)
        record(s + " with_name", lambda: str(p.with_name("other.json")), True)
        record(s + " with_suffix", lambda: str(p.with_suffix(".json")), True)
        record(s + " with_stem", lambda: str(p.with_stem("x")), True)
        record(s + " relative_to", lambda: str(p.relative_to("C:/Users")), True)
        record(s + " is_relative_to", lambda: [p.is_relative_to("C:\\Users"), p.is_relative_to("c:/users/me")])
        record(s + " equal to the other spelling", lambda: [p == other, hash(p) == hash(other), p == W(s.upper())])
        record(s + " match", lambda: [p.match("*.gz"), p.match("Me\\*"), p.match("me/*.brep"), p.match("*")])
        record(s + " full_match", lambda: [p.full_match("C:/Users/**"), p.full_match("**/*.step"),
                                           p.full_match("C:\\Users\\*\\*"), p.full_match("relative/a/*.txt"), p.full_match("**"),
                                           p.full_match("**/me/*", case_sensitive=False), p.full_match("C:/Users/Me/*", case_sensitive=True),
                                           p.full_match(W("//server/share/**")), p.full_match("*")])
        record(s + " ordering", lambda: [p < W("C:/Users/Me/b"), p <= other, p > W("A:/"), p < W("C:/Users/Me b")])
    record("sorted", lambda: [x.as_posix() for x in sorted([W("C:/b"), W("C:\\a"), W("c:/A/x"), W("relative"), W("C:\\B\\y")])])
    # A space and a hyphen come before the separator in the code table: parts, not text, decide the order.
    record("sorted by parts", lambda: [x.as_posix() for x in sorted([W("C:/a-b"), W("C:/a/b"), W("C:\\a b"), W("C:/a.b/c")])])
    record("set", lambda: len({W("C:/a/b"), W("C:\\a\\b"), W("c:\\A\\B"), W("C:/a/c")}))
    record("dict key", lambda: {W("C:/a/b"): 1}.get(W("C:\\A\\b")))

    root = P(tempfile.mkdtemp()).resolve()
    folder = root / "Sub Dir"
    record("mkdir", lambda: (folder.mkdir(), (folder / "deep" / "er").mkdir(parents=True))[1])
    record("write", lambda: [(folder / "a.txt").write_text("\u00d8\u00d7", encoding="utf-8"), (folder / "b.step").write_bytes(b"step")])
    record("exists", lambda: [(folder / "a.txt").exists(), folder.is_dir(), (folder / "a.txt").is_file(), (root / "missing").exists()])
    record("read", lambda: (folder / "a.txt").read_text(encoding="utf-8"))
    record("open", lambda: open(folder / "b.step", "rb").read().decode())
    record("os.open", lambda: os.close(os.open(folder / "b.step", os.O_RDONLY)))
    record("iterdir", lambda: sorted(str(x.relative_to(root)) for x in folder.iterdir()), True)
    record("iterdir names", lambda: sorted(x.name for x in folder.iterdir()))
    record("iterdir children equal", lambda: sorted(folder.iterdir()) == sorted([folder / "a.txt", folder / "b.step", folder / "deep"]))
    record("glob", lambda: sorted(str(x.relative_to(root)) for x in root.glob("*/*.txt")), True)
    record("glob children equal", lambda: list(root.glob("**/a.txt")) == [folder / "a.txt"])
    record("glob full_match", lambda: [x.full_match("**/Sub Dir/*.step") for x in root.glob("*/*.step")])
    record("rglob", lambda: sorted(x.name for x in root.rglob("*")))
    record("walk", lambda: sorted((str(d.relative_to(root)), sorted(f)) for d, _, f in root.walk()), True)
    record("resolve", lambda: str((folder / ".." / "Sub Dir" / "a.txt").resolve().relative_to(root)), True)
    record("resolve equal", lambda: (folder / "deep" / ".." / "a.txt").resolve() == folder / "a.txt")
    record("absolute", lambda: P("relative").absolute() == P.cwd() / "relative")
    record("os.path.join", lambda: os.path.relpath(os.path.join(folder, "a.txt"), root), True)
    record("os.path functions", lambda: [os.path.basename(folder / "a.txt"), os.path.isfile(folder / "a.txt"),
                                         os.path.getsize(folder / "b.step"), os.path.splitext(folder / "a.txt")[1]])
    record("os.listdir", lambda: sorted(os.listdir(folder)))
    record("stat", lambda: [(folder / "b.step").stat().st_size, (folder / "b.step").lstat().st_size])
    record("samefile", lambda: (folder / "b.step").samefile(str(folder / "b.step").replace("/", "\\")))
    record("rename", lambda: [(folder / "b.step").rename(folder / "c.step").name, sorted(os.listdir(folder))])
    record("replace", lambda: [(folder / "c.step").replace(folder / "d.step").name, sorted(os.listdir(folder))])
    record("shutil.copy", lambda: os.path.basename(shutil.copy(folder / "d.step", folder / "deep")))
    record("subprocess", lambda: subprocess.run([P(sys.executable), "-I", "-c",
                                                 "import os, sys; print(sorted(os.listdir()), os.path.relpath(sys.argv[1]), os.path.isfile(sys.argv[1]))",
                                                 folder / "a.txt"], cwd=folder, capture_output=True, text=True, check=True).stdout)
    record("chdir", lambda: [os.chdir(folder), sorted(os.listdir("."))][1])
    os.chdir(root.anchor)
    record("rmtree", lambda: [shutil.rmtree(folder), folder.exists()])
    record("unlink missing", lambda: (root / "gone.txt").unlink())
    record("rmdir", lambda: [root.rmdir(), root.exists()])
    print(json.dumps(results))
""")


def by_separator(value):
    if isinstance(value, str):
        return value.replace("\\", "/")
    if isinstance(value, list):
        return [by_separator(item) for item in value]
    return value


def worker_program(folder, text, profile=True):
    """LAD's layout: Engine/worker.py with the sandbox profile beside it."""
    engine = folder / "Engine"
    engine.mkdir(exist_ok=True)
    (engine / "worker.py").write_text(text)
    if profile:
        (engine / "script.sb").write_text("(version 1)\n")
    return engine / "worker.py"


class WorkerPathTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name).resolve()

    def run_python(self, *arguments, **options):
        # The child's temporary files go in this test's folder, not in Windows' own.
        return subprocess.run([sys.executable, "-I", "-B", *map(str, arguments)], capture_output=True, text=True, check=True,
                              env=clean_environment(TEMP=str(self.folder), TMP=str(self.folder)), **options).stdout

    def test_only_lads_worker_writes_paths_in_foundations_form(self):
        show = "import os, pathlib, sys\np = pathlib.Path(r'C:\\Users\\Me\\model.brep')\nprint(str(p), os.fspath(p))\n"
        worker = worker_program(self.folder, show)
        self.assertEqual(self.run_python(worker).split(), ["C:/Users/Me/model.brep"] * 2)
        # Named on the command line in Foundation's form and relative to the current directory: the same.
        self.assertEqual(self.run_python(worker.as_posix()).split(), ["C:/Users/Me/model.brep"] * 2)
        self.assertEqual(self.run_python("Engine/worker.py", cwd=self.folder).split(), ["C:/Users/Me/model.brep"] * 2)
        # A worker.py without LAD's profile beside it, another file beside the profile, and code given
        # on the command line are not LAD's worker.
        elsewhere = self.folder / "elsewhere"
        elsewhere.mkdir()
        lone = worker_program(elsewhere, show, profile=False)
        (worker.parent / "helper.py").write_text(show)
        for arguments in ([lone], [worker.parent / "helper.py"], ["-c", show]):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.run_python(*arguments).split(), ["C:\\Users\\Me\\model.brep"] * 2)

    def test_pathlib_answers_are_the_same_but_for_the_separator(self):
        script = self.folder / "battery.py"
        script.write_text(PATHLIB_BATTERY, encoding="utf-8")
        plain = json.loads(self.run_python(script, "off", cwd=self.folder))
        foundation = json.loads(self.run_python(script, "on", cwd=self.folder))
        self.assertEqual([label for label, _, _ in plain], [label for label, _, _ in foundation])
        self.assertGreater(len(plain), 350)
        for (label, text, before), (_, _, after) in zip(plain, foundation):
            with self.subTest(label=label):
                if text:
                    self.assertEqual(by_separator(after), by_separator(before))
                else:
                    self.assertEqual(after, before)
        written = {label: value for label, _, value in foundation}
        unchanged = {label: value for label, _, value in plain}
        # The point of it: a drive path and a UNC path are written with forward slashes...
        self.assertEqual(written["C:\\Users\\Me\\model.tar.gz str"], "C:/Users/Me/model.tar.gz")
        self.assertEqual(written["\\\\server\\share\\x\\y.step fspath"], "//server/share/x/y.step")
        self.assertEqual(written["relative\\a\\b.txt join"], "relative/a/b.txt/child/leaf.brep")
        self.assertNotIn("\\", json.dumps(written["iterdir"]))
        # ...and a name in a device namespace, which Windows reads literally, is not.
        for device in ("\\\\.\\pipe\\lad-start-1", "\\\\?\\C:\\very\\long\\name.brep"):
            self.assertEqual(written[device + " str"], unchanged[device + " str"])
            self.assertEqual(written[device + " fspath"], device)

    def test_the_workers_own_json_gives_a_drive_path_in_the_apps_form(self):
        # result.json and the replies as the worker writes them, and the same through a module it loads.
        writes = textwrap.dedent(r"""
            import json, pathlib, sys
            sys.path.insert(0, str(pathlib.Path(sys.argv[0]).parent))
            import helper
            value = {"brepPath": str(pathlib.Path(r"C:\Users\Me\model.brep")), "stepPath": r"C:\Users\Me\model.step",
                     "unc": r"\\server\share\x.step", "pipe": r"\\.\pipe\lad-start-1", "device": r"\\?\C:\x",
                     "relative": "model.brep", "mixed": ["D:/x", {"deep": "e:\\y"}], "text": "see C:/x", "drive": "C:",
                     "posix": "/usr/bin", "mac": "/C:/already", "C:/key": 1, "number": 2}
            with open(sys.argv[1], "w") as stream:
                json.dump(value, stream)
            print(json.dumps(value))
            print(helper.write(value))
        """)
        worker = worker_program(self.folder, writes)
        (worker.parent / "helper.py").write_text("import json\ndef write(value):\n    return json.dumps(value)\n")
        lines = self.run_python(worker, self.folder / "dumped.json").splitlines()
        written, through_helper = json.loads(lines[0]), json.loads(lines[1])
        self.assertEqual(json.loads((self.folder / "dumped.json").read_text()), written)
        self.assertEqual(written, {
            "brepPath": "/C:/Users/Me/model.brep", "stepPath": "/C:/Users/Me/model.step", "unc": "//server/share/x.step",
            "pipe": r"\\.\pipe\lad-start-1", "device": r"\\?\C:\x", "relative": "model.brep",
            "mixed": ["/D:/x", {"deep": "/e:/y"}], "text": "see C:/x", "drive": "C:", "posix": "/usr/bin",
            "mac": "/C:/already", "C:/key": 1, "number": 2})
        # What another module writes, even inside the worker, is as Python writes it.
        self.assertEqual(through_helper["brepPath"], "C:/Users/Me/model.brep")
        self.assertEqual(through_helper["stepPath"], r"C:\Users\Me\model.step")
        # Any other program writes JSON as Python does.
        plain = self.folder / "plain.py"
        plain.write_text(writes.replace("import helper", "helper = None").replace("print(helper.write(value))", ""))
        self.assertEqual(json.loads(self.run_python(plain, self.folder / "plain.json").splitlines()[0])["stepPath"],
                         r"C:\Users\Me\model.step")

    def test_the_worker_and_the_agent_server_read_the_apps_form(self):
        (self.folder / "request.json").write_text("{}")
        reads = textwrap.dedent(r"""
            import json, os, pathlib, sys
            message = json.loads(sys.stdin.read())
            output = pathlib.Path(message["output"])
            # Printed as lines: the worker's own JSON would write the paths in the app's form.
            print("\n".join(map(str, [output, (output / "request.json").is_file(), pathlib.Path("/C:"),
                                       pathlib.PureWindowsPath("C:/a") / "/D:/b", pathlib.Path("/usr/bin"),
                                       pathlib.Path(r"/C:\x\y"), pathlib.Path(message["output"]) == pathlib.Path(str(output))])))
        """)
        mac = "/" + self.folder.as_posix()
        message = json.dumps({"output": mac})
        worker = worker_program(self.folder, reads)
        tools = self.folder / "tools"
        tools.mkdir()
        (tools / "agent-tools.json").write_text("[]")
        agent_server = tools / "agent_server.py"
        agent_server.write_text(reads)
        # The worker writes its paths with forward slashes; the agent server as Python does.
        expected_worker = [self.folder.as_posix(), "True", "C:/", "D:/b", "/usr/bin", "C:/x/y", "True"]
        expected_agent = [str(self.folder), "True", "C:\\", "D:\\b", "\\usr\\bin", "C:\\x\\y", "True"]
        for program, expected in ((worker, expected_worker), (agent_server, expected_agent)):
            with self.subTest(program=program.name):
                self.assertEqual(self.run_python(program, input=message).splitlines(), expected)
        # Any other program reads it as Python does: a folder called C: at the root of the current drive.
        other = self.folder / "other.py"
        other.write_text(reads)
        seen = self.run_python(other, input=message).splitlines()
        self.assertEqual(seen[:2], [mac.replace("/", "\\"), "False"])

    def test_open_and_the_os_file_functions_read_the_apps_form_in_the_worker_and_agent_server(self):
        # What an agent-written program does with a path LAD gave it, as LAD's sandbox probe does.
        uses = textwrap.dedent(r"""
            import io, os, sys
            folder = sys.stdin.read().strip()
            def attempt(body):
                try:
                    return repr(body())
                except OSError as error:
                    return type(error).__name__ + " " + str(error.errno)
            print("\n".join([
                attempt(lambda: open(folder + "/data.txt").read()),
                attempt(lambda: io.open(folder + "/data.txt", "rb").read()),
                attempt(lambda: os.close(os.open(folder + "/data.txt", os.O_RDONLY)) or "opened"),
                attempt(lambda: os.stat(folder + "/data.txt").st_size),
                attempt(lambda: [os.path.exists(folder), os.path.isdir(folder), os.path.isfile(folder + "/data.txt"),
                                 os.path.getsize(folder + "/data.txt")]),
                attempt(lambda: sorted(os.listdir(folder))[:2]),
                attempt(lambda: sorted(entry.name for entry in os.scandir(folder))[:2]),
                attempt(lambda: [os.makedirs(folder + "/made/deeper", exist_ok=True), os.mkdir(folder + "/made2"),
                                 os.rename(folder + "/made2", folder + "/made3"), os.rmdir(folder + "/made3")] and "made"),
                attempt(lambda: [open(folder + "/new.txt", "w").write("x"), os.replace(folder + "/new.txt", folder + "/moved.txt"),
                                 os.remove(folder + "/moved.txt")] and "written"),
                attempt(lambda: os.path.abspath(folder + "/data.txt").replace("\\", "/")),
                attempt(lambda: open("/usr/bin/nothing-here")),
            ]))
        """)
        (self.folder / "data.txt").write_text("data")
        mac = "/" + self.folder.as_posix()
        worker = worker_program(self.folder, uses)
        tools = self.folder / "tools"
        tools.mkdir()
        (tools / "agent-tools.json").write_text("[]")
        (tools / "agent_server.py").write_text(uses)
        expected = ["'data'", "b'data'", "'opened'", "4", "[True, True, True, 4]", "['Engine', 'data.txt']",
                    "['Engine', 'data.txt']", "'made'", "'written'", repr(self.folder.as_posix() + "/data.txt"),
                    "FileNotFoundError 2"]
        for program in (worker, tools / "agent_server.py"):
            with self.subTest(program=program.parent.name):
                self.assertEqual(self.run_python(program, input=mac).splitlines(), expected)
        # Any other program reads LAD's form as Python does, and cannot open it.
        other = self.folder / "other.py"
        other.write_text(uses)
        self.assertEqual(self.run_python(other, input=mac).splitlines()[0], "OSError 22")

    def test_the_agent_server_writes_windows_form_to_the_agent_and_lads_form_to_lad(self):
        writes = textwrap.dedent(r"""
            import json, sys
            text = "Rendered /C:/Users/Me/ws/renders/view.png; see file:///C:/x"
            value = {"content": [{"type": "text", "text": text}], "path": "/C:/Users/Me/ws/x.step",
                     "workspace": r"C:\Users\Me\ws", "relative": "renders/view.png"}
            def reply(identity, result):
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": identity, "result": result}) + "\n")
            def call(name, arguments):
                sys.stdout.write(json.dumps({"id": "1", "name": name, "arguments": arguments}) + "\n")
            def other():
                sys.stdout.write(json.dumps(value) + "\n")
            reply(1, value)
            call("render", value)
            other()
        """)
        tools = self.folder / "tools"
        tools.mkdir()
        (tools / "agent-tools.json").write_text("[]")
        (tools / "agent_server.py").write_text(writes)
        to_agent, to_lad, unchanged = map(json.loads, self.run_python(tools / "agent_server.py").splitlines())
        # To the agent: every path in LAD's form, embedded or whole, in Windows' form; a URL left alone.
        self.assertEqual(to_agent["result"]["content"][0]["text"], "Rendered C:/Users/Me/ws/renders/view.png; see file:///C:/x")
        self.assertEqual(to_agent["result"]["path"], "C:/Users/Me/ws/x.step")
        self.assertEqual(to_agent["result"]["workspace"], r"C:\Users\Me\ws")
        # To LAD: a whole Windows drive path in LAD's form; text and relative paths as they were.
        self.assertEqual(to_lad["arguments"]["workspace"], "/C:/Users/Me/ws")
        self.assertEqual(to_lad["arguments"]["path"], "/C:/Users/Me/ws/x.step")
        self.assertEqual(to_lad["arguments"]["content"][0]["text"], "Rendered /C:/Users/Me/ws/renders/view.png; see file:///C:/x")
        self.assertEqual(to_lad["arguments"]["relative"], "renders/view.png")
        # Any other function of the server writes JSON as Python does.
        self.assertEqual(unchanged["workspace"], r"C:\Users\Me\ws")
        self.assertEqual(unchanged["path"], "/C:/Users/Me/ws/x.step")

    def test_outside_a_sandbox_a_private_folder_is_made_as_python_makes_it(self):
        # Inside WinSwiftUI's sandbox (an AppContainer) os.mkdir(..., 0o700) inherits its parent's list;
        # that is checked under LAD's own profile by WinSwiftUI's LADWorkerSandboxTests. Outside, os.mkdir is Python's.
        check = "import nt, os, sitecustomize; print(os.mkdir is nt.mkdir, sitecustomize._in_app_container())"
        self.assertEqual(self.run_python("-c", check).split(), ["True", "False"])

    def test_a_named_pipe_is_opened_by_its_own_name(self):
        name = rf"\\.\pipe\lad-worker-paths-{os.getpid()}"
        # A byte pipe (PIPE_TYPE_BYTE is 0), as LAD's FIFO becomes.
        pipe = _winapi.CreateNamedPipe(name, _winapi.PIPE_ACCESS_INBOUND, _winapi.PIPE_WAIT, 1, 0, 65536, 0, _winapi.NULL)
        self.addCleanup(_winapi.CloseHandle, pipe)
        writer = worker_program(self.folder, "import pathlib, sys\nwith open(pathlib.Path(sys.argv[1]), 'w') as s: s.write('started')\n")
        child = subprocess.Popen([sys.executable, "-I", "-B", str(writer), name], env=clean_environment())
        self.addCleanup(child.wait, 30)
        _winapi.ConnectNamedPipe(pipe, False)
        self.assertEqual(_winapi.ReadFile(pipe, 64)[0], b"started")
        self.assertEqual(child.wait(30), 0)


class StackDumpTests(unittest.TestCase):
    def test_stacks_are_written_on_a_timer_only_when_asked(self):
        sleeper = "import time\ndef waiting_here():\n    time.sleep(3.5)\nwaiting_here()\n"
        asked = subprocess.run([sys.executable, "-I", "-c", sleeper], capture_output=True, text=True, timeout=60,
                               env=clean_environment(LAD_RUNTIME_DUMP_STACKS_AFTER="1"))
        self.assertEqual(asked.returncode, 0, asked.stderr)
        self.assertGreaterEqual(asked.stderr.count("most recent call first"), 2, asked.stderr)
        self.assertIn("waiting_here", asked.stderr)
        plain = subprocess.run([sys.executable, "-I", "-c", sleeper], capture_output=True, text=True, timeout=60,
                               env=clean_environment())
        self.assertEqual(plain.stderr, "")


if __name__ == "__main__":
    unittest.main()
