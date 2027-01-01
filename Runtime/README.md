# LAD's CAD runtime for Windows

LAD computes its geometry in a Python worker that runs CadQuery on OpenCascade. On macOS the app carries a payload, a standalone Python with pinned wheels, and installs it on first use. This directory builds the same payload for Windows x64: the same Python version and the same package versions, in the shape LAD's unmodified installer and worker accept.

Nothing downloaded is committed. The recipe is; the payload is built.

## From a clean checkout to a LAD.exe that finds its runtime

WinSwiftUI's `Scripts\build-app.ps1 <this recipe>` builds LAD.exe, and then the recipe's `after-build.ps1` runs the two scripts below: `build-runtime.ps1` (the first time about 15 minutes and a 325 MB download; afterwards nothing) and `install-runtime.ps1 -Engine`, which puts the payload and LAD's Engine beside LAD.exe, in `Contents\Resources`.

Then run `<WinSwiftUI>\Apps\LAD\.build\x86_64-unknown-windows-msvc\debug\LAD.exe`. The first design it builds makes LAD install the runtime under `%LOCALAPPDATA%\LAD\Runtimes\<identifier>`, which takes a few minutes (unpacking 1.1 GB and warming its bytecode); later starts reuse it.

A design's path on the command line opens it, as a file opened from Explorer does, and LAD then installs its runtime and builds it with no further input (measured 2026-12-01: the installation takes about 45 seconds, and the design's measurements show within a minute of launch once the runtime is installed). LAD looks for Codex and Claude Code in the real profile, whatever `USERPROFILE` says, because Windows Foundation's home directory comes from the account, and its model menu starts the agent it finds to list its models. To run it without any agent, as a test or a picture of the window must, name agents that do not exist in its argument domain, which Foundation reads and which is not saved:

```powershell
LAD.exe "<copy of Examples>\Mounting Bracket.lad" -codexPath C:/none/codex -claudePath C:/none/claude -agentVendor codex
```

WinSwiftUI's `Scripts\snapshot-app.ps1 -Arguments …` passes them. Its empty profile holds what LAD derives from `LOCALAPPDATA` and `TEMP`, its runtime and build folders included.

## Building

```powershell
.\Runtime\build-runtime.ps1          # LAD's checkout: -Upstream, by default the one WinSwiftUI beside this recipe made
```

It needs Windows' own `curl.exe` and `tar.exe` and a network connection, and nothing else: it does not use an installed Python, installs nothing outside `Runtime\build`, and changes no setting of the machine. A second run with unchanged inputs does nothing.

The result is `Runtime\build\payload\manifest.json` and `payload.tar.gz`. The build directory is ignored by git. It also keeps the downloads (`downloads`, `wheels`) and a copy of the standalone Python that drives the build (`driver-…`).

## Installing it for LAD.exe

```powershell
.\Runtime\install-runtime.ps1 -Engine     # or: -Root <dir>
```

LAD looks for its bundled payload in `<root>\CADRuntime`, where `<root>` is the folder named by `LAD_ROOT`, or else `<folder of LAD.exe>\Contents\Resources` if that holds `Engine\worker.py`, or else the current directory. The script's header says this in full. LAD then unpacks the payload itself, on first use, under `%LOCALAPPDATA%\LAD\Runtimes\<identifier>`.

WinSwiftUI's `Scripts\package-app.ps1 <this recipe>` copies the payload and the engine into a packaged LAD the same way (`Packaging\add-content.ps1`).

## What is here

| File | What it is |
| --- | --- |
| `runtime-source.json` | The standalone Python: its URL on the project's release page and its SHA-256. |
| `runtime-wheels-win_amd64.json` | The lock: every distribution of LAD's `requirements-lock.txt`, at the same version, with its wheel's file name, URL and SHA-256. |
| `lock_wheels.py` | Writes the lock from PyPI's published digests. Run by a person when LAD's pins change; the build never runs it. |
| `build-runtime.ps1`, `build_runtime.py` | The build. The header of `build_runtime.py` lists each requirement of LAD's installer and how the payload meets it. |
| `audit_runtime.py` | The check that every native image's imports resolve inside the payload or in Windows itself. |
| `shims\` | Five modules copied into the payload's site-packages. |
| `install-runtime.ps1` | Puts the built payload where LAD.exe looks. |
| `after-build.ps1` | The recipe's AfterBuild: the two above, after every build of LAD. |
| `prove_runtime.py` | LAD's installer and worker launches, done by hand on the built payload. |
| `probe_job_write_limit.py` | A measurement of what a job object can do about file size, for the sandbox's design. |
| `tests\test_shims.py` | What the shims promise, checked on an installed runtime. |
| `tests\agent_bridge_host.py` | LAD's part in LAD's own tests of the agent server, for Windows: see "Checking a built payload". |

## Trust

- The standalone Python comes from the release that LAD's own `Engine/runtime-source.json` names, in its Windows x64 build. Its SHA-256 is the one that release publishes; the build refuses the file otherwise.
- Wheels come from PyPI's file host only, by the URLs in the lock, and each is refused unless its bytes have the lock's SHA-256. The build checks that the lock names exactly the distributions and versions LAD pins. A pure-Python wheel is the same file LAD installs on macOS, and `lock_wheels.py` checks that its hash equals the one in LAD's lock.
- Wheels are installed by the payload's own pip with `--no-index --find-links <cache> --no-deps --require-hashes`: nothing is fetched at install time, and pip checks each hash again.
- One file is not where its wheel put it: `python\bin\msvcp140.dll`. See below.

## What the build changes after installing the wheels

- **Shims** are copied into `python\bin\Lib\site-packages` (next section).
- **`python3.exe`** is a copy of `python.exe`: LAD asks for `python/bin/python3`.
- **`msvcp140.dll`**, the C++ standard library of Visual C++, is not part of Windows. nlopt and numba import it by name without bringing it, and CadQuery imports nlopt. Four other locked wheels bring their own copy under a private name. The build copies the newest of those, Microsoft's file as the cadquery-ocp wheel carries it, to `python\bin\msvcp140.dll`. Without it the runtime would work only on machines where some other installer happened to put that file in System32.
- **Plug-ins that cannot load are removed**, as LAD does on macOS: CasADi's interfaces to solvers and to MATLAB that are installed separately, and Numba's OpenMP and TBB thread pools. The audit finds them (an import that nothing provides); it removes only files matching the patterns in `build_runtime.py` and stops the build for any other. The manifest lists what was removed.
- **`Scripts`** is removed: its launchers hold the path of the Python that installed them. **`__pycache__`** is removed; LAD's installer writes bytecode on first use.

The manifest records the audit: the count of native images, where their imports resolve, and which Windows libraries they use.

## The shims

LAD's worker and agent server are written for macOS. Five modules give this Python what they use. Each file's header is the full account; in short:

- **`sitecustomize.py`** makes `python -m venv` create `<env>\bin` (LAD uses `venv/bin/python`), makes standard input, output and error UTF-8 (the app and the agents read them so), lets `agent_server.py`, and nothing else, see the macOS names it uses, installs `lad_worker_paths` in LAD's worker and LAD's agent server, writes stack dumps on a timer when asked (below), gives LAD's worker and its mesh tools what `lad_engine_posix` holds for them, makes `time.monotonic()` the clock the app reads, and, in a sandbox, makes a folder asked for with mode `0o700` one the process can use:
  - Since Python 3.13, `os.mkdir(path, 0o700)` on Windows gives the folder a protected access list for the owner, SYSTEM and Administrators (measured under LAD's profile: `D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)`). A process in an AppContainer is let in only by an entry for its container or a capability, and a protected list inherits none from its parent, so LAD's sandboxed worker could not use the folders it made in its output folder: every build that validates its STEP (`tempfile.TemporaryDirectory(prefix=".step-validation-", dir=output)`) failed with "Access is denied".
  - In a process whose token is an AppContainer's (`TokenIsAppContainer`; asked only when `LOCALAPPDATA` is a container's folder), and only there, such a folder inherits its parent's list, as any other mode gives on Windows. The parent is the sandbox's private output folder, so the folder is as private as a Mac's `0o700` would be there. Outside a sandbox nothing changes. WinSwiftUI's `LADWorkerSandboxTests.testAPrivateFolderTheWorkerMakesInItsOutputFolderIsUsableAndStaysPrivate` checks it under LAD's profile.
- **`lad_worker_paths.py`** is for paths in the form LAD writes them on Windows, a Mac app's form, `/C:/Users/me/…` (WinSwiftUI's `Docs/path-form.md`). In LAD's worker only (the program run is a file named `worker.py` with LAD's `script.sb` beside it) it does three things:
  - `str()` and `os.fspath()` of a pathlib path use forward slashes, `C:/…`, which Python and the libraries the worker uses open; Python cannot open `/C:/…`.
  - The worker's own JSON gives a drive path in LAD's form: `json.dumps` and `json.dump` called from `worker.py` itself write a string value that is an absolute drive path as `/C:/…` (a UNC path as `//server/share/…`). The worker reports where it put its results (`brepPath`, `stepPath`) as `str((output / "model.brep").resolve())` in `result.json`, and LAD compares that, as text, with `folder.appendingPathComponent("model.brep").path`, which is `/C:/…/model.brep`. Modules the worker loads, and every other program, write JSON as Python does.
  - pathlib, `open`, `io.open` and the `os` functions a program reaches a file with read LAD's form as the drive path it names: `Path("/C:/…")` is `Path("C:/…")`, and `open("/C:/…")` opens `C:/…`. In `--serve` LAD hands the worker its request and output folders as `/C:/…` inside JSON on standard input, which the launcher's conversion of arguments cannot reach; a program an agent wrote may hold a path LAD gave it (LAD's own sandbox test writes one into a program).

  In LAD's agent server (`agent_server.py` with `agent-tools.json` beside it) it reads LAD's form the same way, for the `image_path` results LAD writes for it, and converts the server's own JSON in both directions: what it returns to the agent (`reply`) in Windows' form, every path in LAD's form in any string losing its first slash, since the agent opens those paths with its own tools; what it passes LAD (`call`) with a whole Windows drive path in LAD's form, since an agent hands back the paths it was given and LAD takes a path as absolute only if it starts with `/`.

  Equality, hashing, ordering and `full_match` still work on pathlib's own string, and a device name (`\\.\pipe\…`, `\\?\…`) keeps its backslashes and is never written in LAD's form; `tests\test_shims.py` runs a battery of pathlib operations with and without the module and requires the same answers but for the separator, and checks the JSON and the reading in the worker, the agent server and another program.
- **`lad_agent_posix.py`** implements those names: directory descriptors (`os.open(…, dir_fd=…)`, `O_DIRECTORY`, `O_NOFOLLOW`, `os.replace` and `os.unlink` with directory descriptors), `fcntl.flock`, and `select.kqueue` for a directory's changes, a process's exit, what a pipe holds and a directory's lock let go of. Windows can do nearly all of this, so it is the real behaviour: a link planted in the workspace is refused, not followed.
  - The locks are how LAD and the agent server each see that the other is still there: LAD holds one on the bridge folder for as long as it lives, the server one on each request for as long as the agent waits. They are the locks of WinSwiftUI's `flock` (its `Docs/darwin-descriptors.md`; `Sources/Darwin/Locks.swift`), and both sides must keep to one protocol: on a file, a byte locked at a fixed offset far beyond its end, and any marker a child process was left with; on a directory, of which Windows locks no bytes, the marker alone, a named event made from the folder's identity.
  - Windows announces the end of a named event to nobody, so a lock on a directory is looked at twice a second, only while a call waits for LAD (about 30 µs a look). The server learns that LAD has ended within half a second. Everything else it waits for reaches it as an event.
  - Standard input is watched by a thread that reads no bytes from it, a read that ends when there is something to read and takes nothing out. While it is out, every other call on that pipe waits behind it, so nothing else may ask the pipe anything.
  - `import fcntl` works in `agent_server.py` alone. Python's own `pathlib`, `subprocess`, `mailbox` and `xmlrpc.server` try it, and take it to mean POSIX.
- **`lad_engine_posix.py`** is what LAD's engine uses of macOS besides paths, each with its real behaviour:
  - **FIFOs, in LAD's worker.** A FIFO is the marker file that WinSwiftUI's FIFOs are (its `Docs/darwin-descriptors.md`, "FIFOs"): an empty file whose `wsu.fifo` stream names the pipe behind it. `Path.is_fifo()` is true of one, and `os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)` opens its pipe, which is what tells LAD that the worker has written its copies of a design's inputs; the worker then waits for LAD to remove the FIFO before it runs the design's program. `os.mkfifo` makes a FIFO that is only there: the worker leaves `.program` as it starts a program, and LAD takes a failure that follows for the program's. In the sandbox the launcher makes it, on the worker's request (`WSU_SANDBOX_BROKER`; WinSwiftUI's `Docs/process-and-sandbox.md`, "What the child asks for"), since nothing a sandboxed process makes for itself is kept from it, and LAD's profile keeps a FIFO from removal. `open(fifo)` to read opens that pipe too, so a read of a FIFO waits for its writer, as the worker's read of a request that is a FIFO does.
  - **A crash that reads as one, in LAD's worker.** The worker asks `faulthandler` for the stacks of every thread on a fault, and LAD names the program's line from them. `faulthandler.register(signal.SIGTRAP, …)` and `signal.SIGTRAP`, which Windows' Python lacks, exist there: a trap is an exception on Windows, which the handler `faulthandler.enable` installs already writes the stacks for. An abort ends the process as a fast failure (`0xC0000409`), which the launcher reports to LAD as `SIGABRT`; with `faulthandler` enabled, Windows' C runtime would have ended it with exit status 3, an ordinary exit. Measured on this runtime: a fault in native code under a program's call ends the worker with `0xC0000005`, a breakpoint with `0x80000003`, `os.abort()` with `0xC0000409`, each with `Current thread … File "<LAD model>", line N` on standard error. `signal.SIGKILL` exists there too, and `os.kill(pid, signal.SIGKILL)` ends a process with the status the launcher reports as SIGKILL, which LAD reads as the system's having stopped the engine.
  - **A refusal that reads as a Mac's, in LAD's sandboxed worker.** Where Windows refuses the worker a file ("access denied"), `open` and the `os` functions that reach a file raise what a Mac's sandbox raises, `[Errno 1] Operation not permitted`: LAD tells a design that reached outside its folder by those words. Outside a sandbox, and for any other error, nothing changes.
  - **The deadline timer of `mesh_tools.py`.** A mesh operation ends its process at its deadline with a timer of libdispatch's, which it reaches through `ctypes.CDLL(None)`, because nothing written in Python interrupts a native call. For code in a file of that name `ctypes.CDLL(None)` is an object with those libdispatch functions over a timer of Windows' own, whose callback the system calls on a thread of its own: the process ends with status 0 at the deadline, in the middle of a native call that holds the interpreter (tested).
  - **The clock.** LAD hands the worker deadlines as readings of its own clock, the time the machine has been awake, which on a Mac is `time.monotonic()`. On Windows Python's monotonic clock also counts the time asleep (measured: 0.4 s apart on a machine that had not slept, and all the sleep since it started otherwise). In every Python of this runtime `time.monotonic()` and `time.monotonic_ns()` read the app's clock. It never steps back: what Python's clock is ahead by is measured between two readings of Python's clock, and a measure across a moment in which the thread lost the processor is dropped.
- **`resource.py`** gives `RLIMIT_FSIZE`, the worker's bound on the size of any file an agent-written program writes. Windows has no such limit, and this is the one place where the real behaviour is not available. The module keeps the limit and ends the process when a file it can see has passed it; it cannot refuse the write, and the program it bounds could stop it. The bound that cannot be evaded has to be set from outside the process, by the sandbox.

## What the launcher must do

The shim's `Process` and the sandbox (work package 2.5) start these programs. For this payload they must:

1. Start `python3` and `venv/bin/python` as the same path with `.exe`.
2. Give the child `SystemRoot`, and `USERPROFILE` from `HOME`: CadQuery cannot be imported when Python cannot name a home directory, and Windows Python does not read `HOME`.
3. Give the worker `PYTHONUTF8=1`. LAD starts it with `LC_ALL=C`, under which Python on macOS runs in UTF-8 mode. Python 3.14 on Windows reads the request and writes text files in the ANSI code page unless told otherwise, and a design that contains `Ø` or `×` is misread.
4. In the sandbox, start `<home>\python.exe` (`home` from `venv\pyvenv.cfg`) with `__PYVENV_LAUNCHER__` set to the venv's `python.exe`, not the venv's `python.exe` itself. That file is CPython's redirector: it starts the interpreter as a second process, which the sandbox forbids. The variable's value must be written with backslashes: given `C:/…/venv/bin/python.exe`, Python starts but does not recognise the venv. Outside the sandbox the redirector works, and ending it ends the interpreter.
5. Pass a FIFO argument as the Windows pipe name. The worker opens it like a file.
6. Let the sandboxed worker read the FIFOs LAD makes in its build folder, keep it from removing any, and make the FIFO it asks for (`lad_engine_posix`, above).
7. End the worker with the app. LAD does that itself on a Mac, with a shell and a watcher around every engine process (`EngineProcessGuard`); the recipe's `Overlay\EngineProcessEnding.swift` takes that file's place and has the launcher do it (`Process._wsuEndsWithApp`).
8. Report a fault as the signal a Mac sends for it: LAD tells a crash of the CAD kernel, which is the design's failure, from the engine's being ended from outside.
9. Bound what the worker writes. LAD counts the bytes a process writes and stops it past its allowance; the launcher reports that count. What Windows cannot count or refuse, space taken without a write call, stays unbounded: WinSwiftUI's `Docs/process-and-sandbox.md`, "What it does not match".

Items 3 and 4 are work package 2.5B's. Until they are on `main`, LAD's sandboxed launches of the worker (every build) fail; `prove_runtime.py` sets them by hand.

The paths the worker reports agree with LAD's own in every other respect without help: LAD resolves each build folder with `realpath` before it gives it to the worker, and the worker's `Path.resolve()` asks Windows for the same final path (long names, real case, upper-case drive letter, links followed). The general layer's directory lookups (`FileManager.temporaryDirectory`, `urls(for:in:)` and the rest; `Sources/FoundationCompat/DirectoryLookups.swift`) return the file system's own spelling too, so a path LAD derives from them and one it resolved agree as they do on a Mac. The launcher hands the worker its arguments and environment (`--request`, `--output`, `TMPDIR`, `HOME`, `LAD_MODEL_OUTPUT`) as `C:/…`, without the first slash of LAD's form; what LAD writes inside files and JSON reaches the worker as LAD wrote it, `/C:/…`, which the shim reads.

## Checking a built payload

```powershell
$python = (Get-ChildItem Runtime\build\driver-*\python\python.exe).FullName
& $python -I -B Runtime\prove_runtime.py --lad ..\WinSwiftUI\Apps\LAD\Upstream
```

`prove_runtime.py` performs LAD's installer steps and its worker launches by hand, with the commands and environment LAD would use, and prints what came back. It installs under `%LOCALAPPDATA%\Temp\lad-rt`, a root as short as LAD's own, because Windows loads no DLL from a path longer than 259 characters and a build directory is deep; remove that folder afterwards. With the runtime it leaves there:

```powershell
$runtime = (Get-ChildItem $env:LOCALAPPDATA\Temp\lad-rt\py*\python\bin\python3.exe).FullName
& $runtime -I -B -m unittest discover -s Runtime\tests -v          # the shims
# LAD's own engine tests, from a copy of LAD's Engine, Scripts, Examples and .github folders:
Copy-Item <this recipe>\Runtime\tests\agent_bridge_host.py Engine\tests
$env:PYTHONUTF8 = '1'; & $runtime -m unittest discover -s Engine/tests -v
```

The file copied over LAD's own of that name plays LAD's part in the tests of the agent server: LAD's imports `fcntl`, which this runtime shows to `agent_server.py` alone.

LAD's Swift tests that build with the real worker, with that installed runtime (`InstalledRuntime`) and the payload it came from (`RuntimePayload`), which WinSwiftUI's test runner hands the recipe's `Tests\setup.ps1`. LAD's tests keep their runtime beside the checkout, which for them is the run's folder (`LAD_ROOT`): the payload in `.build\cad-runtime\arm64`, and the installed runtime in `.build\cad-runtime\installed`, through a junction that the setup makes and the runner removes, alone, before the folder. From WinSwiftUI:

```powershell
.\Scripts\test-app.ps1 ..\WinSwiftUI-LAD -BuildOnly          # build LAD's tests
$env:LAD_RUN_ENGINE_TESTS = '1'
$env:WSU_VIRTUAL_EXECUTABLES = '/bin/sh=C:\Program Files\Git\usr\bin\sh.exe;/usr/bin/python3=C:\Program Files\Python312\python.exe'
.\Scripts\run-app-tests.ps1 ..\WinSwiftUI-LAD -Filter '^LADTests\.(EngineServiceTests|CADRuntimeManagerTests)/' -Setup @{
    RuntimePayload = '..\WinSwiftUI-LAD\Runtime\build\payload'
    InstalledRuntime = (Get-ChildItem $env:LOCALAPPDATA\Temp\lad-rt\py* -Directory).FullName }
```

`/bin/sh` is Git's real shell, `usr\bin\sh.exe`, not its wrapper `bin\sh.exe`: the wrapper starts the shell as a second process and keeps the streams it was given, so a script that closes its output is not seen to (LAD's `AgentProcessPipesTests`). The runner puts the shell's own folder, where its tools are, last on the tests' PATH.

`CADRuntimeManagerTests/testOfflineInstallationCoalescesAndSurvivesPayloadRemoval` runs LAD's own installer on the payload, in a folder of its own about 130 characters deep in the test's temporary directory. With the 20-character identifier (`build_runtime.py`, requirement 1) the installation, its warm-up and the offline reinstallation complete there. The test still fails three checks: it looks for bytecode under `python/lib/python3.14/site-packages`, macOS's layout; it expects `pyvenv.cfg` to hold `home` in the Mac form, which LAD's adapter writes in Windows' form; and a few modules whose bytecode path, with the suffix of the temporary file Python writes it through first, passes 259 characters there are compiled again. Under `%LOCALAPPDATA%\LAD\Runtimes` nothing comes near the limit: the loader fails only when the installation's folder is longer than about 152 characters.

### A Python process that hangs

With `LAD_RUNTIME_DUMP_STACKS_AFTER=<seconds>` in its environment, every Python of this runtime writes the stacks of all its threads to standard error each time that many seconds pass, until it exits (`faulthandler.dump_traceback_later(..., repeat=True)`, set up by `sitecustomize`). Nothing sets it by default. It reaches a process only through its environment: set it in the shell that runs LAD's engine tests (`$env:LAD_RUNTIME_DUMP_STACKS_AFTER = '120'`) and it reaches the test runner and every child a test starts with the inherited environment; a child given an explicit environment, as LAD gives its worker, does not see it unless that environment names it. Where standard error goes nowhere (a `pythonw` process), nothing is written.
