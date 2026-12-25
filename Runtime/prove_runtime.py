"""LAD's installer and worker launches, done by hand on the built payload.

Work package 2.5 (the shim's Process, its launch mapping and the sandbox) is
not built yet. This file starts ordinary processes with exactly what LAD's
unmodified code passes, after the translations that Docs/process-and-sandbox.md
gives the launch mapping, and nothing else:

  * /usr/bin/tar is Windows' tar.exe;
  * a missing path with no extension is the same path with ".exe";
  * the child gets LAD's explicit environment, plus SystemRoot, TEMP and TMP
    from TMPDIR, USERPROFILE from HOME, and the Windows system directory for a
    PATH of macOS system directories;
  * a FIFO argument is the name of a Windows named pipe.

Paths are written as Foundation's URL.path writes them on Windows: C:/Users/...

It adds one variable that the launch mapping does not have yet and the worker
needs: PYTHONUTF8=1 (see README.md). Pass --no-utf8 to see what happens without.

Nothing here is a launcher: it is a record of the commands, and of what came
back. It installs under <build>\\installed, not under the user's profile.

Usage: <build>\\driver-*\\python\\python.exe -I -B prove_runtime.py --lad <LAD checkout> [--build DIR]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid

import _winapi

SYSTEM = Path(os.environ["SystemRoot"]) / "System32"


def swift(path):
    """A path as Foundation's URL.path gives it on Windows."""
    return str(path).replace("\\", "/")


def executable(path):
    """Steps 1 and 2 of the launch pipeline."""
    if path == "/usr/bin/tar":
        return str(SYSTEM / "tar.exe")
    return path if os.path.exists(path) or os.path.splitext(path)[1] else path + ".exe"


def mapped(environment, utf8):
    """Step 4 of the launch pipeline, for an explicit environment."""
    result = dict(environment, SystemRoot=os.environ["SystemRoot"])
    if "TMPDIR" in result:
        result["TEMP"] = result["TMP"] = result["TMPDIR"]
    if "HOME" in result:
        result["USERPROFILE"] = result["HOME"]
    if result.get("PATH") == "/usr/bin:/bin":
        result["PATH"] = str(SYSTEM)
    if utf8:
        result["PYTHONUTF8"] = "1"
    return result


def start(program, arguments, directory, environment, utf8=True, **streams):
    command = [executable(program)] + arguments
    print("  > " + subprocess.list2cmdline(command), flush=True)
    return subprocess.Popen(command, cwd=directory, env=mapped(environment, utf8), **streams)


def digest(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load_manifest(directory):
    """CADRuntimePayload.load."""
    data = (directory / "manifest.json").read_bytes()
    payload = json.loads(data)
    assert len(data) <= 65_536 and payload["formatVersion"] == 1 and payload["architecture"] == "arm64"
    assert re.fullmatch(r"[A-Za-z0-9._-]{1,160}", payload["identifier"]) and payload["identifier"] not in (".", "..")
    assert payload["archive"] == "payload.tar.gz" and re.fullmatch(r"[0-9a-f]{64}", payload["sha256"])
    return payload


def installer_run(program, arguments, directory, allow_bytecode_writes=False):
    """CADRuntimeInstaller.run: its environment, null input and output, errors to a log."""
    temporary = Path(directory) / ".preparation"
    temporary.mkdir(exist_ok=True)
    environment = {"PATH": "/usr/bin:/bin", "HOME": swift(temporary), "TMPDIR": swift(temporary),
                   "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "LANG": "en_US.UTF-8",
                   "MPLCONFIGDIR": swift(temporary), "XDG_CACHE_HOME": swift(temporary)}
    if allow_bytecode_writes:
        del environment["PYTHONDONTWRITEBYTECODE"]
    try:
        with open(temporary / "stderr.log", "wb") as log:
            # The installer's own launches say -I, which ignores PYTHONUTF8; they need none.
            status = start(program, arguments, directory, environment, utf8=False, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=log).wait(600)
        if status:
            raise SystemExit(f"exit status {status}:\n{(temporary / 'stderr.log').read_text(errors='replace')[-2000:]}")
    finally:
        shutil.rmtree(temporary)


def install(payload_directory, root, reuse=False):
    """CADRuntimeInstaller.install, statement by statement."""
    payload = load_manifest(payload_directory)
    root.mkdir(parents=True, exist_ok=True)
    destination = root / payload["identifier"]
    python = swift(destination / "venv/bin/python")
    marker = destination / ".ready"
    if reuse and marker.exists() and marker.read_text() == payload["sha256"] and os.path.isfile(executable(python)):
        print("  already installed: .ready names this payload, as LAD checks on every later start")
        return python, destination
    if destination.exists():
        shutil.rmtree(destination)
    archive = payload_directory / payload["archive"]
    assert digest(archive) == payload["sha256"], "integrity check"
    staging = root / f".install-{str(uuid.uuid4()).upper()}"
    staging.mkdir()
    installer_run("/usr/bin/tar", ["-xzf", swift(archive), "-C", swift(staging), "--no-same-owner"], staging)
    base = swift(staging / "python/bin/python3")
    assert os.path.isfile(executable(base)), "python/bin/python3 is not an executable file"
    installer_run(base, ["-I", "-B", "-m", "venv", "--copies", "--system-site-packages", "--without-pip",
                         swift(staging / "venv")], staging)
    configuration = (f"home = {swift(destination / 'python/bin')}\n"
                     "include-system-site-packages = true\n"
                     f"version = {payload['pythonVersion']}\n"
                     f"executable = {swift(destination / 'python/bin/python3')}\n")
    (staging / "venv/pyvenv.cfg").write_bytes(configuration.encode())
    print("  venv/bin after venv:", sorted(os.listdir(staging / "venv/bin")))
    for file in (staging / "venv/bin").iterdir():
        if file.name.startswith("activate") or file.name == "Activate.ps1":
            file.unlink()
    print("  venv/bin as LAD leaves it:", sorted(os.listdir(staging / "venv/bin")))
    staging.rename(destination)
    print("  pyvenv.cfg:\n    " + configuration.replace("\n", "\n    ").rstrip())
    # The runtime is complete before its bytecode is: LAD marks it ready, then compiles every module.
    (destination / ".ready").write_text(payload["sha256"])
    started = time.monotonic()
    installer_run(python, ["-I", "-c", WARM_BYTECODE], destination, allow_bytecode_writes=True)
    print(f"  warmBytecode: {time.monotonic() - started:.1f} s, "
          f"{sum(1 for _ in (destination / 'python').rglob('*.pyc'))} .pyc files written "
          f"for {sum(1 for _ in (destination / 'python').rglob('*.py'))} .py files")
    (destination / ".bytecode-ready").write_text(f"2:{payload['sha256']}")
    return python, destination


# CADRuntimeInstaller.warmBytecode's program. Its pattern leaves the packages' tests out on a Mac; on
# Windows the paths it is matched against have backslashes, so nothing is left out.
WARM_BYTECODE = """import compileall, re, sysconfig
library = sysconfig.get_path("stdlib")
compileall.compile_dir(library, quiet=2, rx=re.compile(re.escape(library) + "/(.+/)?tests?/"))
import cadquery as cq
assert cq.Workplane("XY").box(2, 3, 4).val().Volume() > 23.99
"""


def worker_environment(folder):
    """EngineService.workerEnvironment."""
    (folder / "tmp").mkdir(parents=True, exist_ok=True)
    return {"PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "LC_ALL": "C", "HOME": swift(Path.home()),
            "PYTHONUNBUFFERED": "1", "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "MPLCONFIGDIR": swift(folder / ".matplotlib"), "XDG_CACHE_HOME": swift(folder / ".cache"),
            "TMPDIR": swift(folder / "tmp"), "LAD_MODEL_OUTPUT": swift(folder)}


# An agent-written program, as LAD would stage it. It also reports what it can
# see of the process it runs in, which is how this file learns that.
PROGRAM = """
import json, os, sys, resource
with open(os.path.join(os.environ["LAD_MODEL_OUTPUT"], "seen.json"), "w") as stream:
    json.dump({"executable": sys.executable, "prefix": sys.prefix, "base_prefix": sys.base_prefix,
               "parent": os.getppid(), "utf8_mode": sys.flags.utf8_mode, "stderr": sys.stderr.encoding,
               "fsize": resource.getrlimit(resource.RLIMIT_FSIZE),
               "characters": [ord(character) for character in "Ø×"]}, stream)
plate = cq.Workplane("XY").box(80, 50, 6).edges("|Z").fillet(4)
result = plate.faces(">Z").workplane().rarray(60, 30, 2, 2).hole(6.5)
"""


def stage(folder, title="Plate, 80 × 50 mm"):
    folder.mkdir(parents=True)
    request = {"title": title, "summary": "A filleted plate with four Ø6.5 holes.", "units": "mm", "script": PROGRAM}
    # JSONEncoder writes characters outside ASCII as themselves, in UTF-8.
    (folder / "request.json").write_bytes(json.dumps(request, ensure_ascii=False).encode("utf-8"))
    return worker_environment(folder)


def report(folder, status):
    log = (folder / "stderr.log").read_text(encoding="utf-8", errors="replace").strip()
    if status or not (folder / "result.json").exists():
        raise SystemExit(f"  worker exit status {status}\n{log[-3000:]}")
    result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    seen = json.loads((folder / "seen.json").read_text())
    brep = folder / "model.brep"
    print(f"  result: solids {result['solids']}, faces {result['faces']}, volume {result['volume']:.3f} mm3, "
          f"bounds {[round(value, 3) for value in result['bounds']]}")
    print(f"  model.brep: {brep.stat().st_size} bytes, begins {brep.read_bytes()[:19]!r}")
    print("  the program's text reached it " + ("as written" if seen["characters"] == [0xD8, 0xD7] else
                                             f"MISREAD: its two characters Ø× arrived as code points {seen['characters']}"))
    print(f"  brepPath as the worker writes it: {result['brepPath']}")
    print(f"  the same path as Foundation writes it: {swift(folder / 'model.brep')}")
    print(f"  the program saw: {seen}")
    if log:
        print("  stderr.log: " + log[-600:].replace("\n", "\n    "))
    return result, seen


def build(python, worker, folder, arguments, program=None, extra=None, utf8=True):
    """EngineProcessJob: the working directory, the three streams, and the wait."""
    environment = stage(folder)
    environment.update(extra or {})
    with open(folder / "stderr.log", "wb") as log, open(folder / ".lease", "wb") as lease:
        process = start(program or python, [swift(worker)] + arguments, folder, environment, utf8=utf8,
                        stdin=lease, stdout=subprocess.DEVNULL, stderr=log)
        return process, process.wait(600)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--lad", required=True, type=Path, help="LAD's checkout; only its Engine folder is read, from a copy")
    parser.add_argument("--build", type=Path, default=Path(__file__).resolve().parent / "build")
    # Windows loads no DLL from a path longer than 259 characters, and the build
    # directory of a worktree is deep. LAD's own root is %LOCALAPPDATA%\LAD\Runtimes;
    # the default here is as short, and is not the user's real one.
    parser.add_argument("--root", type=Path, default=Path(os.environ["LOCALAPPDATA"]) / "Temp/lad-rt",
                        help="the installation root to use in place of %%LOCALAPPDATA%%\\LAD\\Runtimes")
    parser.add_argument("--no-utf8", action="store_true", help="leave PYTHONUTF8 out of the worker's environment")
    parser.add_argument("--reuse", action="store_true", help="keep a runtime that an earlier run installed")
    options = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    utf8 = not options.no_utf8
    build_directory = options.build.resolve()
    # LAD's sources are read only: the engine runs from a copy, as it does from the app's resources.
    engine = build_directory / "lad/Engine"
    if engine.exists():
        shutil.rmtree(engine)
    shutil.copytree(options.lad / "Engine", engine)
    worker = engine / "worker.py"
    scratch = build_directory / "proof"
    if scratch.exists():
        shutil.rmtree(scratch)

    print("1. LAD's installer (CADRuntimeInstaller.install)")
    python, destination = install(build_directory / "payload", options.root.resolve(), options.reuse)
    print(f"  returns {python}")
    assert os.path.isfile(executable(python))
    files = [path for path in destination.rglob("*") if path.is_file() and "__pycache__" not in path.parts]
    longest = max(files, key=lambda path: len(str(path)))
    native = max((path for path in files if path.suffix.lower() in (".dll", ".pyd", ".exe")), key=lambda path: len(str(path)))
    print(f"  {len(files)} files, {sum(path.stat().st_size for path in files) / 1e6:.0f} MB installed")
    print(f"  longest path {len(str(longest))} characters, {len(str(longest.relative_to(destination)))} of them inside the runtime: "
          f"{longest.relative_to(destination)}")
    print(f"  longest path of a native image {len(str(native))}, {len(str(native.relative_to(destination)))} inside: "
          f"{native.relative_to(destination)}")

    print("\n2. A build as LAD starts one outside the sandbox: <venv python> worker.py --request ...")
    folder = scratch / "direct"
    process, status = build(python, worker, folder, ["--request", swift(folder / "request.json"), "--output", swift(folder),
                                                     "--threads", "2", "--defer-step"], utf8=utf8)
    _, seen = report(folder, status)
    print(f"  the worker's parent is {'this process' if seen['parent'] == os.getpid() else 'the venv redirector, not this process'}"
          f" (started {process.pid}, parent seen {seen['parent']})")

    print("\n3. The same build as the sandbox must start it: the interpreter itself, told which venv it serves")
    # sandbox-exec's arguments name <venv>/bin/python, which on Windows is CPython's
    # redirector and starts a second process. The sandbox allows one process, so the
    # launch has to be of <home>\python.exe with __PYVENV_LAUNCHER__, which is all
    # that the redirector itself does. The variable is written with backslashes:
    # given C:/.../venv/bin/python.exe, Python starts outside the venv.
    folder = scratch / "sandbox-form"
    interpreter = swift(destination / "python/bin/python")
    process, status = build(python, worker, folder, ["--request", swift(folder / "request.json"), "--output", swift(folder),
                                                     "--threads", "2", "--defer-step"], program=interpreter,
                            extra={"__PYVENV_LAUNCHER__": str(Path(executable(python)))}, utf8=utf8)
    _, seen = report(folder, status)
    assert seen["parent"] == os.getpid() and Path(seen["prefix"]) == destination / "venv"
    print("  one process: the worker's parent is this process, and it runs in the venv")

    print("\n4. A prepared worker: --await-build <FIFO>, with the FIFO as a named pipe")
    folder = scratch / "prepared"
    environment = stage(folder)
    name = rf"\\.\pipe\lad-start-{uuid.uuid4()}"
    # PIPE_ACCESS_OUTBOUND; a byte pipe with blocking calls; one instance.
    pipe = _winapi.CreateNamedPipe(name, 0x2, 0, 1, 4096, 4096, 0, _winapi.NULL)
    with open(folder / "stderr.log", "wb") as log, open(folder / ".lease", "wb") as lease:
        process = start(python, [swift(worker), "--await-build", name, "--output", swift(folder)], folder, environment,
                        utf8=utf8, stdin=lease, stdout=subprocess.DEVNULL, stderr=log)
        started = time.monotonic()
        try:
            _winapi.ConnectNamedPipe(pipe)   # returns when the worker has loaded CadQuery and opened its end
        except OSError as error:
            if error.winerror != 535:        # ERROR_PIPE_CONNECTED: it already had
                raise
        print(f"  the worker opened the pipe after {time.monotonic() - started:.1f} s; it is still running: {process.poll() is None}")
        _winapi.WriteFile(pipe, json.dumps({"threads": 2, "deferStep": True, "verifyLater": True}).encode())
        _winapi.CloseHandle(pipe)        # closing the writer is the end of file the worker reads to
        status = process.wait(600)
    result, _ = report(folder, status)
    print(f"  pendingValidationHash: {result['pendingValidationHash']}")

    print("\n5. The serving worker: worker.py --serve, one JSON line each way")
    folder = scratch / "serve"
    environment = worker_environment(folder)
    (folder / "job").mkdir()
    (folder / "job/request.json").write_text('{"operation":"runtime"}')
    with open(folder / "stderr.log", "wb") as log:
        process = start(python, [swift(worker), "--serve"], folder, environment, utf8=utf8,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
        line = json.dumps({"id": 7, "request": swift(folder / "job/request.json"), "output": swift(folder / "job"), "threads": 2})
        process.stdin.write(line.encode() + b"\n")
        process.stdin.flush()
        reply = process.stdout.readline()
        process.stdin.close()
        status = process.wait(60)
    print(f"  reply bytes: {reply!r}; exit status after stdin closed: {status}")
    print(f"  result.json: {(folder / 'job/result.json').read_text()}")
    assert json.loads(reply) == {"id": 7, "status": "complete"} and status == 0

    print("\n6. Process.terminate() on the venv python: does the interpreter it started end too?")
    folder = scratch / "terminate"
    folder.mkdir()
    code = ("import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(120)")
    process = start(python, ["-I", "-c", code, swift(folder / "pid")], folder, worker_environment(folder), utf8=utf8)
    while not (folder / "pid").exists() or not (folder / "pid").read_text():
        time.sleep(0.1)
    interpreter_pid = int((folder / "pid").read_text())
    handle = _winapi.OpenProcess(0x00100000, False, interpreter_pid)   # SYNCHRONIZE
    process.terminate()
    ended = _winapi.WaitForSingleObject(handle, 10_000) == 0
    _winapi.CloseHandle(handle)
    print(f"  started {process.pid} (the redirector), which started {interpreter_pid} (the interpreter); "
          f"after terminating the first, the second {'ended' if ended else 'IS STILL RUNNING'}")
    assert ended
    print("\nAll steps completed.")
