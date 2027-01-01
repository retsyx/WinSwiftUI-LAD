"""What lad_engine_posix promises LAD's worker and mesh tools, checked on a built and installed runtime.

    <runtime>\\python\\bin\\python3.exe -I -B -m unittest discover -s Runtime\\tests -v

LAD's worker and mesh_tools.py are stood in for by files of those names that
make the same calls, since the shims go by the file's name. What the sandbox
adds, a FIFO the launcher makes and one the app wrote before the worker read
it, is covered from the app's side by WinSwiftUI's tests
(SandboxRulesTests, LADWorkerSandboxTests).

A test that aborts a process leaves a report with Windows' error reporting,
as every fast failure does; it runs only with LAD_RUNTIME_TEST_ABORT=1.
"""
import _winapi
import ctypes
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest

# What Engine/mesh_tools.py does to end its process at a deadline.
MESH_TOOLS = textwrap.dedent("""
    import time
    def _exit_at(moment):
        import ctypes
        system=ctypes.CDLL(None)
        pointer,number=ctypes.c_void_p,ctypes.c_uint64
        system.dispatch_get_global_queue.restype=system.dispatch_source_create.restype=pointer
        system.dispatch_time.restype=number
        queue=pointer(system.dispatch_get_global_queue(ctypes.c_long(0),ctypes.c_ulong(0)))
        kind=pointer(ctypes.addressof(ctypes.c_char.in_dll(system,"_dispatch_source_type_timer")))
        timer=pointer(system.dispatch_source_create(kind,number(0),number(0),queue))
        start=number(system.dispatch_time(number(0),ctypes.c_int64(max(0,int((moment-time.monotonic())*1e9)))))
        system.dispatch_source_set_timer(timer,start,number(2**64-1),number(0))
        system.dispatch_source_set_event_handler_f(timer,ctypes.cast(system._exit,pointer))
        system.dispatch_resume(timer)
        return lambda:system.dispatch_source_cancel(timer)
    def system():
        import ctypes
        return ctypes.CDLL(None)
""")

# What Engine/worker.py does with FIFOs and with faulthandler, and then what its last argument says.
WORKER = textwrap.dedent("""
    import faulthandler, json, os, signal, sys, time
    from pathlib import Path
    def report_crashes():
        faulthandler.enable(file=2, c_stack=False)
        faulthandler.register(signal.SIGTRAP, file=2, chain=True)
    def hand_over(fifo):
        if not fifo.is_fifo():
            return "no fifo"
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        try:
            while fifo.exists():
                time.sleep(0.001)
        finally:
            os.close(reader)
        return "handed over"
    report_crashes()
    folder, what = Path(sys.argv[1]), sys.argv[2]
    if what == "names":
        os.mkfifo(folder / ".program", 0o600)
        try:
            os.mkfifo(folder / ".program", 0o600)
            again = "made"
        except FileExistsError:
            again = "exists"
        print(json.dumps({"fifo": (folder / ".program").is_fifo(), "plain": (folder / "plain").is_fifo(),
                          "missing": (folder / "missing").is_fifo(), "again": again, "nonblock": os.O_NONBLOCK,
                          "trap": signal.SIGTRAP, "enabled": faulthandler.is_enabled()}))
    elif what == "hand-over":
        print(hand_over(folder / "inputs"))
    elif what == "read":
        print(json.dumps([(folder / "request").stat().st_size, (folder / "request").read_text()]))
    elif what == "killed":
        print(signal.SIGKILL, flush=True)
        os.kill(os.getpid(), signal.SIGKILL)
    elif what == "mkfifo":
        try:
            os.mkfifo(folder / sys.argv[3], 0o640)
            print("made")
        except OSError as error:
            print(type(error).__name__, error.errno)
    else:
        program = {"fault": "import faulthandler\\ndef fault():\\n    faulthandler._read_null()\\n\\nfault()\\n",
                   "trap": "import ctypes\\n\\nctypes.windll.kernel32.DebugBreak()\\n",
                   "abort": "import os\\nos.abort()\\n"}[what]
        exec(compile(program, "<LAD model>", "exec"), {})
""")


def run(arguments, **options):
    return subprocess.run([sys.executable, "-I", "-B", *map(str, arguments)], capture_output=True, text=True, timeout=120, **options)


class Folder(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name).resolve()

    def write(self, name, text):
        (self.folder / name).write_text(text)
        return self.folder / name


class ClockTests(Folder):
    @staticmethod
    def awake():
        ticks = ctypes.c_ulonglong()
        ctypes.WinDLL("kernelbase").QueryUnbiasedInterruptTimePrecise(ctypes.byref(ticks))
        return ticks.value / 1e7

    def test_monotonic_is_the_time_the_machine_has_been_awake(self):
        # The clock WinSwiftUI gives the app for a Mac's CLOCK_UPTIME_RAW, which a deadline the app hands over is read by.
        for _ in range(50):
            before, now, after = self.awake(), time.monotonic(), self.awake()
            self.assertLessEqual(before - 0.002, now)
            self.assertLessEqual(now, after + 0.002)
        self.assertAlmostEqual(time.monotonic_ns() / 1e9, time.monotonic(), delta=0.01)
        self.assertEqual((time.monotonic.__module__, time.monotonic.__name__), ("time", "monotonic"))

    def test_it_never_steps_back_and_a_new_process_reads_the_same_clock(self):
        last = time.monotonic_ns()
        until = last + 600_000_000
        while last < until:
            now = time.monotonic_ns()
            self.assertGreaterEqual(now, last)
            last = now
        child = float(run(["-c", "import time; print(time.monotonic())"]).stdout)
        self.assertAlmostEqual(child, time.monotonic(), delta=5)
        self.assertLessEqual(child, time.monotonic())

    def test_a_thread_that_loses_the_processor_between_the_two_clocks_does_not_make_it_leap_or_step_back(self):
        import lad_engine_posix
        # Two clocks of the test's own: Python's, and the system's, which it is 5 s ahead of.
        ahead, python = 5_000_000_000, [1_000_000_000_000]
        waits = []

        def system():
            # What the thread waits before the system's clock is read.
            python[0] += waits.pop(0) if waits else 0
            return python[0] - ahead

        real = lad_engine_posix._awake_ns
        clock = lad_engine_posix._make_clock(lambda: python[0])
        lad_engine_posix._awake_ns = system
        self.addCleanup(setattr, lad_engine_posix, "_awake_ns", real)
        # The clock was made over the real system's clock: its first measure over the test's sets it right.
        python[0] += 300_000_000
        clock()
        last = clock()
        self.assertEqual(last, python[0] - ahead)
        for wait in (400_000_000, 0, 700_000_000, 0, 0):
            python[0] += 260_000_000
            waits.append(wait)
            asked = python[0]
            value = clock()
            self.assertGreaterEqual(value, last, f"it stepped back after a wait of {wait} ns")
            # The time it was asked at: the wait that followed is not added to it.
            self.assertEqual(value, asked - ahead, f"it leapt after a wait of {wait} ns")
            last = value
        # Time spent asleep, which Python's clock counts and the system's does not, is still taken out.
        python[0] += 3_600_000_000_000
        ahead += 3_600_000_000_000
        python[0] += 260_000_000
        self.assertEqual(clock(), python[0] - ahead)


class DeadlineTimerTests(Folder):
    def setUp(self):
        super().setUp()
        self.write("mesh_tools.py", MESH_TOOLS)

    def program(self, text):
        return run(["-c", "import sys; sys.path.insert(0, sys.argv[1])\nimport ctypes, time, mesh_tools\n" + textwrap.dedent(text),
                    self.folder])

    def test_the_timer_ends_the_process_as_if_it_had_finished_during_a_native_call(self):
        began = time.monotonic()
        # Like the CAD kernel, a call through PyDLL keeps the interpreter to itself.
        done = self.program("""
            mesh_tools._exit_at(time.monotonic() + 1.5)
            print("waiting", flush=True)
            ctypes.PyDLL("kernel32").Sleep(60000)
            print("returned")
            sys.exit(7)
        """)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, "waiting\n")
        self.assertGreater(time.monotonic() - began, 1.4)
        self.assertLess(time.monotonic() - began, 30)

    def test_a_cancelled_timer_does_not_fire_and_a_passed_deadline_fires_at_once(self):
        done = self.program("""
            cancel = mesh_tools._exit_at(time.monotonic() + 0.3)
            cancel()
            cancel()
            time.sleep(1)
            print("still here", flush=True)
            mesh_tools._exit_at(time.monotonic() - 5)
            ctypes.PyDLL("kernel32").Sleep(60000)
            sys.exit(7)
        """)
        self.assertEqual((done.returncode, done.stdout), (0, "still here\n"), done.stderr)

    def test_only_mesh_tools_has_a_process_image_and_only_what_it_uses_is_in_it(self):
        done = self.program("""
            try:
                ctypes.CDLL(None)
                print("an image elsewhere")
            except TypeError:
                print("none elsewhere")
            try:
                ctypes.PyDLL(None)
            except TypeError:
                print("none for PyDLL")
            system = mesh_tools.system()
            for name in ("dispatch_async", "sleep", "getpid"):
                print(name, hasattr(system, name))
            try:
                ctypes.c_char.in_dll(system, "_dispatch_main_q")
            except ValueError as error:
                print("no other value")
            print(ctypes.c_int.in_dll(ctypes.pythonapi, "Py_OptimizeFlag").value, ctypes.c_char.in_dll(ctypes.pythonapi, "Py_OptimizeFlag").value)
            print(isinstance(system, ctypes.CDLL), isinstance(ctypes.CDLL("kernel32"), ctypes.CDLL))
        """)
        self.assertEqual(done.stdout.splitlines(), [
            "none elsewhere", "none for PyDLL", "dispatch_async False", "sleep False", "getpid False", "no other value", "0 b'\\x00'",
            "True True"], done.stderr)


class WorkerTests(Folder):
    def setUp(self):
        super().setUp()
        self.engine = self.folder / "Engine"
        self.engine.mkdir()
        (self.engine / "worker.py").write_text(WORKER)
        (self.engine / "script.sb").write_text("(version 1)")
        self.output = self.folder / "out"
        self.output.mkdir()
        (self.output / "plain").write_bytes(b"")

    def worker(self, *arguments, **options):
        return run([self.engine / "worker.py", self.output, *arguments], **options)

    def test_the_worker_makes_and_recognises_a_fifo(self):
        import json
        done = self.worker("names")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {"fifo": True, "plain": False, "missing": False, "again": "exists",
                                                   "nonblock": 0x04000000, "trap": 5, "enabled": True})
        # The marker: an empty file whose stream says it is a FIFO, here one with no pipe.
        self.assertEqual((self.output / ".program").read_bytes(), b"")
        self.assertEqual(Path(str(self.output / ".program") + ":wsu.fifo").read_bytes(), b"")

    def test_no_other_program_has_the_names(self):
        for module, name in ((os, "mkfifo"), (os, "O_NONBLOCK"), (signal, "SIGTRAP"), (__import__("faulthandler"), "register")):
            self.assertFalse(hasattr(module, name), name)
        (self.output / ".program").write_bytes(b"")
        Path(str(self.output / ".program") + ":wsu.fifo").write_bytes(b"")
        self.assertFalse((self.output / ".program").is_fifo())
        # A file named worker.py without LAD's profile beside it is another program.
        (self.engine / "script.sb").unlink()
        done = self.worker("names")
        self.assertIn("has no attribute 'register'", done.stderr)

    def test_opening_the_apps_fifo_is_seen_by_the_app_and_the_worker_waits_for_the_fifo_to_go(self):
        # The app's side, by hand: a pipe it writes, and the marker that names it.
        name = rf"\\.\pipe\lad-runtime-test-{os.getpid()}-{time.monotonic_ns()}"
        pipe = _winapi.CreateNamedPipe(name, 0x2, 0, 1, 4096, 4096, 0, 0)   # PIPE_ACCESS_OUTBOUND; a byte pipe that waits
        self.addCleanup(_winapi.CloseHandle, pipe)
        fifo = self.output / "inputs"
        fifo.write_bytes(b"")
        Path(str(fifo) + ":wsu.fifo").write_text(name)
        worker = subprocess.Popen([sys.executable, "-I", "-B", str(self.engine / "worker.py"), str(self.output), "hand-over"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(worker.kill)
        # Waits until the worker has the pipe open, which is the app's sign.
        _winapi.ConnectNamedPipe(pipe, overlapped=False)
        time.sleep(0.3)
        self.assertIsNone(worker.poll(), "the worker went on while the FIFO was there")
        fifo.unlink()
        out, err = worker.communicate(timeout=60)
        self.assertEqual((worker.returncode, out), (0, "handed over\n"), err)

    def test_reading_a_fifo_the_ordinary_way_waits_for_what_its_writer_sends(self):
        name = rf"\\.\pipe\lad-runtime-test-{os.getpid()}-{time.monotonic_ns()}"
        pipe = _winapi.CreateNamedPipe(name, 0x2, 0, 1, 4096, 4096, 0, 0)   # PIPE_ACCESS_OUTBOUND; a byte pipe that waits
        fifo = self.output / "request"
        fifo.write_bytes(b"")
        Path(str(fifo) + ":wsu.fifo").write_text(name)
        worker = subprocess.Popen([sys.executable, "-I", "-B", str(self.engine / "worker.py"), str(self.output), "read"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(worker.kill)
        _winapi.ConnectNamedPipe(pipe, overlapped=False)
        # Nobody has written: the read is not over, where the marker, an empty file, would have ended it at once.
        time.sleep(0.5)
        self.assertIsNone(worker.poll(), "the read ended before anything was written")
        _winapi.WriteFile(pipe, b'{"operation": "runtime"}')
        _winapi.CloseHandle(pipe)
        out, err = worker.communicate(timeout=60)
        self.assertEqual((worker.returncode, out), (0, '[0, "{\\"operation\\": \\"runtime\\"}"]\n'), err)

    def test_sigkill_ends_the_worker_as_killed(self):
        done = self.worker("killed")
        # What WinSwiftUI's launcher reads as "ended by signal 9".
        self.assertEqual((done.returncode & 0xFFFFFFFF, done.stdout), (0xC0000009, "9\n"), done.stderr)
        self.assertFalse(hasattr(signal, "SIGKILL"), "another program has the name")

    def test_a_fifo_is_asked_of_the_launcher_where_it_offers_its_channel(self):
        # The launcher's side of the channel, by hand: two pipes whose ends the worker inherits.
        requests_read, requests_write = _winapi.CreatePipe(None, 0)
        replies_read, replies_write = _winapi.CreatePipe(None, 0)
        for handle in (requests_write, replies_read):
            os.set_handle_inheritable(handle, True)
        asked, answers = [], iter(["0", "17", "1"])

        def serve():
            line = b""
            while True:
                try:
                    data, _ = _winapi.ReadFile(requests_read, 1)
                except OSError:
                    return
                line += data
                if line.endswith(b"\n"):
                    asked.append(line.decode("utf-8"))
                    line = b""
                    _winapi.WriteFile(replies_write, (next(answers) + "\n").encode())

        threading.Thread(target=serve, daemon=True).start()
        environment = {**os.environ, "WSU_SANDBOX_BROKER": f"{requests_write},{replies_read}"}
        startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [requests_write, replies_read]})
        outcomes = [self.worker("mkfifo", name, env=environment, startupinfo=startup).stdout.strip()
                    for name in (".program", ".program", "refused")]
        for handle in (requests_write, replies_read, requests_read, replies_write):
            _winapi.CloseHandle(handle)
        # The launcher's answer is the worker's error; the worker itself makes nothing.
        self.assertEqual(outcomes, ["made", "FileExistsError 17", "PermissionError 1"])
        self.assertEqual(asked, [f"mkfifo 640 {self.output / name}\n" for name in (".program", ".program", "refused")])
        self.assertEqual(sorted(path.name for path in self.output.iterdir()), ["plain"])

    def crash(self, what):
        done = self.worker(what)
        # What LAD reads of the worker's standard error: the stack of the thread that crashed, down to the program's line.
        stacks = done.stderr[done.stderr.rindex("Current thread 0x"):].split("\n\n")[0]
        self.assertIn("(most recent call first):", stacks)
        return done.returncode & 0xFFFFFFFF, re.search(r'File "<LAD model>", line (\d{1,6}) in ', stacks), done.stderr

    def test_a_native_fault_leaves_the_programs_line_and_ends_the_process_as_the_fault(self):
        code, line, text = self.crash("fault")
        self.assertEqual(code, 0xC0000005, text)
        self.assertEqual(line[1], "3", text)
        self.assertTrue(text.startswith("Windows fatal exception: access violation"), text)

    def test_a_trap_leaves_the_programs_line(self):
        code, line, text = self.crash("trap")
        self.assertEqual(code, 0x80000003, text)
        self.assertEqual(line[1], "3", text)

    @unittest.skipUnless(os.environ.get("LAD_RUNTIME_TEST_ABORT") == "1", "an abort leaves a report with Windows' error reporting")
    def test_an_abort_ends_the_process_as_a_fast_failure_and_not_with_status_3(self):
        code, line, text = self.crash("abort")
        self.assertEqual(code, 0xC0000409, text)
        self.assertEqual(line[1], "2", text)
        self.assertIn("Fatal Python error: Aborted", text)


class RefusalTests(Folder):
    def test_access_denied_becomes_a_macs_refusal_and_nothing_else_does(self):
        import errno
        import lad_engine_posix
        denied = PermissionError(errno.EACCES, "Access is denied", "C:/outside/request.json", 5)
        refused = lad_engine_posix.refused_as_a_mac(denied)
        self.assertEqual((type(refused), refused.errno, str(refused)),
                         (PermissionError, errno.EPERM, "[Errno 1] Operation not permitted: 'C:/outside/request.json'"))
        plain = PermissionError(errno.EACCES, "Permission denied", "C:/outside")
        self.assertEqual(str(lad_engine_posix.refused_as_a_mac(plain)), "[Errno 1] Operation not permitted: 'C:/outside'")
        moved = PermissionError(errno.EACCES, "Access is denied", "C:/a", 5, "C:/outside/b")
        self.assertEqual(str(lad_engine_posix.refused_as_a_mac(moved)), "[Errno 1] Operation not permitted: 'C:/a' -> 'C:/outside/b'")
        # A file in use is a PermissionError on Windows too, and no refusal.
        for other in (PermissionError(errno.EACCES, "in use", "C:/x", 32), FileNotFoundError(errno.ENOENT, "none", "C:/x"), ValueError("x")):
            self.assertIs(lad_engine_posix.refused_as_a_mac(other), other)

    def test_a_sandboxed_workers_file_calls_word_it_so_and_no_other_program_does(self):
        # Opening a folder as a file is refused with "permission denied" outside a sandbox too: the one
        # refusal a test has without one.
        program = textwrap.dedent("""
            import os, sys
            for call in (lambda: open(sys.argv[1]), lambda: os.open(sys.argv[1], os.O_RDONLY)):
                try:
                    call()
                except OSError as error:
                    print(type(error).__name__, error.errno, error)
            try:
                os.stat(os.path.join(sys.argv[1], "missing"))
            except OSError as error:
                print(type(error).__name__, error.errno)
        """)
        plain = run(["-c", program, self.folder])
        self.assertEqual([line.split()[:2] for line in plain.stdout.splitlines()],
                         [["PermissionError", "13"], ["PermissionError", "13"], ["FileNotFoundError", "2"]], plain.stderr)
        worded = run(["-c", "import lad_engine_posix\nlad_engine_posix._install_refusals()\n" + program, self.folder])
        refusal = f"PermissionError 1 [Errno 1] Operation not permitted: {str(self.folder)!r}"
        self.assertEqual(worded.stdout.splitlines(), [refusal, refusal, "FileNotFoundError 2"], worded.stderr)


if __name__ == "__main__":
    unittest.main()
