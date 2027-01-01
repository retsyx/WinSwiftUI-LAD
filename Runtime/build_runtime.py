"""Build LAD's CAD runtime payload for Windows x64.

Run through build-runtime.ps1, which fetches and checks the standalone Python
and then runs this file with it. The machine's own Python takes no part.

The result is build\\payload\\manifest.json and build\\payload\\payload.tar.gz: what
LAD's Scripts/prepare_runtime.py makes for macOS, for Windows. LAD's installer
(CADRuntimeInstaller in Sources/LAD/CADRuntimeManager.swift) is not changed, so
its code fixes the payload's shape. Each requirement, and how it is met:

 1. CADRuntimePayload.load: manifest.json is at most 65,536 bytes, with
    formatVersion 1, archive "payload.tar.gz", sha256 as 64 lower-case hex
    digits, and an identifier of ASCII letters, digits, "-", "_" and ".", at
    most 160 characters. `architecture` must equal LAD's constant
    hostArchitecture, which is the literal "arm64" on every machine.
    THE MANIFEST THEREFORE SAYS "arm64" FOR AN x64 PAYLOAD. The identifier says
    "x64", and the manifest's own keys `platform` and `nativeArchitecture`,
    which LAD ignores, say what the payload really is. The identifier is short,
    `py<major><minor>-x64-<10 digits of the archive's SHA-256>` (20 characters),
    because it is a folder's name in every path of the installation, and
    Windows' loader fails a DLL import outright when any path it tries is
    longer than 259 characters: it tries each dependency's name in each folder
    a package adds, and the longest such path (scipy's OpenBLAS name in
    cadquery_ocp.libs) is 105 characters below that folder. Measured: `import
    OCP` works with the installation 152 characters deep and fails at 156.
    LAD's own installer test installs about 130 characters deep.
 2. The archive's SHA-256 must equal the manifest's. It is unpacked by
    `tar -xzf <archive> -C <dir> --no-same-owner`, which the launch mapping
    gives to Windows' tar.exe. The archive is a plain gzip-compressed tar with
    no links, written here with fixed times and owners, so that the same inputs
    give the same bytes and so the same identifier.
 3. `<dir>/python/bin/python3` must be an executable file. The launch mapping
    reads a missing path with no extension as the same path with ".exe", so
    the archive has python/bin/python3.exe. A Windows Python finds its library
    beside its executable, so the whole installation is under python/bin:
    python/bin/Lib, python/bin/DLLs, python/bin/python314.dll.
 4. `python3 -I -B -m venv --copies --system-site-packages --without-pip
    <dir>/venv` must make `<dir>/venv/bin`, which the installer then lists, and
    whose `python` it finally returns. A stock Windows Python makes
    venv\\Scripts. This payload's sitecustomize (shims/sitecustomize.py) changes
    the directory in sysconfig's "venv" scheme, which is where the venv module
    asks. No file of the standard library is changed.
 5. The installer replaces pyvenv.cfg with `home = <final>/python/bin` and
    `executable = <final>/python/bin/python3`, then runs `<final>/venv/bin/python`.
    On Windows that file is CPython's own venv redirector (venv copies it from
    Lib/venv/scripts/nt). It reads `home` from ..\\pyvenv.cfg and starts
    `<home>\\python.exe`, so the archive has python/bin/python.exe as well as
    python3.exe (the same bytes). `home` is LAD's URL.path, which inside LAD
    is a Mac app's form, `/C:/Users/...`; LAD's adapter writes the file's
    paths in Windows' form, `C:/Users/...` (the recipe's Overlay/VirtualEnvironment.swift),
    which the redirector and Python accept.
 6. It deletes files in venv/bin named `activate*` and `Activate.ps1`. Those are
    what venv puts there besides python.exe, pythonw.exe and deactivate.bat.
 7. warmBytecode runs `<final>/venv/bin/python -I -c "import cadquery as cq, OCP,
    numpy, ssl, venv; assert cq.Workplane('XY').box(2,3,4).val().Volume() >
    23.99"` with bytecode writes allowed. Those modules are in the payload, and
    the payload carries no __pycache__, so the first run writes them.
 8. LAD moves the staging directory to its final name after making the venv.
    Nothing in the payload records where it was unpacked: the scripts that pip
    generates with the build path inside are removed, and pyvenv.cfg is the
    installer's own.

What LAD's worker and agent server assume of macOS is supplied by the modules
in shims\\, copied into the payload's site-packages. See README.md.

Every download is checked against a SHA-256 committed in this directory before
it is used, and wheels are installed from the local cache only.
"""
from __future__ import annotations

import argparse
import calendar
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request

RUNTIME = Path(__file__).resolve().parent
# Run with -I, which leaves this directory off the module path.
sys.path.insert(0, str(RUNTIME))
from audit_runtime import audit_runtime, version_resource  # noqa: E402

TRIPLE = "x86_64-pc-windows-msvc"
SHIMS = ["sitecustomize.py", "resource.py", "lad_agent_posix.py", "lad_worker_paths.py", "lad_engine_posix.py"]
# Optional plug-ins of upstream packages for tools that are installed
# separately (commercial solvers, MATLAB) or for a run-time library that is not
# part of Windows. LAD removes the same ones from its macOS payload. One that
# cannot load is deleted; an image outside this list that cannot load stops the
# build.
REMOVABLE_PLUGINS = [
    "Lib/site-packages/casadi/*.dll",
    "Lib/site-packages/numba/np/ufunc/omppool*.pyd",
    "Lib/site-packages/numba/np/ufunc/tbbpool*.pyd",
]


# The C++ standard library of Visual C++ is not part of Windows; a machine has
# it only if some installer put it there. nlopt and numba import it by its own
# name and do not bring it. Four other locked wheels do bring it, each under a
# name of its own that only that wheel's modules ask for. The copy named here,
# the newest of the four (the build checks that), is copied beside the
# interpreter under its real name, where Windows looks for every module's
# imports. It is Microsoft's file as the locked cadquery-ocp wheel carries it;
# nothing is taken from the build machine.
SUPPLIED_LIBRARIES = {"msvcp140.dll": "Lib/site-packages/cadquery_ocp.libs/msvcp140-*.dll"}


def supply_libraries(home):
    supplied = {}
    for name, pattern in SUPPLIED_LIBRARIES.items():
        sources = sorted(home.glob(pattern))
        if len(sources) != 1:
            raise RuntimeError(f"Expected one file matching {pattern}, found {len(sources)}.")
        version = version_resource(sources[0])[0]
        stem, suffix = name.rsplit(".", 1)
        newer = [path for path in home.rglob(f"{stem}-*.{suffix}") if version_resource(path)[0] > version]
        if newer or not version:
            raise RuntimeError(f"{sources[0].name} is not the newest {name} in the payload: {newer}")
        if (home / name).exists():
            raise RuntimeError(f"The standalone Python already has {name}; remove it from SUPPLIED_LIBRARIES.")
        shutil.copyfile(sources[0], home / name)
        supplied[name] = {"copiedFrom": sources[0].relative_to(home).as_posix(),
                          "version": ".".join(map(str, version)), "sha256": digest(sources[0])}
    return supplied


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def as_stored(path):
    """A text file's bytes with the line endings git stores, whichever a checkout gave it.

    The recipe's and LAD's files go into the fingerprint and the payload in
    this form: git writes them with CRLF in one checkout and LF in the next
    (core.autocrlf), and the payload's identifier must not tell the two apart.
    """
    return path.read_bytes().replace(b"\r\n", b"\n")


def normalized(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def read_lock(lad):
    """The committed wheels, checked to be exactly LAD's pinned distributions."""
    lock = json.loads((RUNTIME / "runtime-wheels-win_amd64.json").read_text(encoding="utf-8"))["wheels"]
    pinned = dict(line.split("==") for line in (lad / "Engine/requirements-lock.txt").read_text().split())
    locked = {wheel["distribution"]: wheel["version"] for wheel in lock}
    if len(locked) != len(lock) or locked != pinned:
        different = sorted(set(pinned.items()) ^ set(locked.items()))
        raise SystemExit(f"runtime-wheels-win_amd64.json does not match LAD's requirements-lock.txt: {different}")
    for wheel in lock:
        name, version = wheel["file"].split("-")[:2]
        if (normalized(name), version) != (normalized(wheel["distribution"]), wheel["version"]):
            raise SystemExit(f"{wheel['file']} is not {wheel['distribution']} {wheel['version']}")
        if not wheel["url"].startswith("https://files.pythonhosted.org/packages/") or not wheel["url"].endswith("/" + wheel["file"]):
            raise SystemExit(f"{wheel['file']}: not a PyPI file URL: {wheel['url']}")
    return lock


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *arguments, **options):
        return None


def fetch(lock, cache):
    """Bring every locked wheel into `cache`. A file with the wrong hash is never kept."""
    cache.mkdir(parents=True, exist_ok=True)
    opener = urllib.request.build_opener(NoRedirect)
    opener.addheaders = [("User-Agent", "python-urllib")]
    for wheel in lock:
        path = cache / wheel["file"]
        if path.is_file() and digest(path) == wheel["sha256"]:
            continue
        partial = path.with_name(path.name + ".partial")
        print(f"fetching {wheel['file']}", file=sys.stderr, flush=True)
        for attempt in range(3):
            try:
                with opener.open(wheel["url"], timeout=120) as response, partial.open("wb") as stream:
                    shutil.copyfileobj(response, stream, 1 << 20)
                break
            except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
                partial.unlink(missing_ok=True)
                if attempt == 2:
                    raise SystemExit(f"{wheel['file']}: {error}")
                time.sleep(5)
        if digest(partial) != wheel["sha256"]:
            partial.unlink()
            raise SystemExit(f"{wheel['file']}: the downloaded bytes do not have the committed SHA-256.")
        partial.replace(path)
    expected = {wheel["file"] for wheel in lock}
    for path in cache.iterdir():
        if path.name not in expected:
            path.unlink()


def fingerprint(lad):
    """Identify the recipe: everything that decides the payload's content."""
    files = [RUNTIME / name for name in ("build_runtime.py", "audit_runtime.py", "runtime-source.json",
                                         "runtime-wheels-win_amd64.json")]
    files += [RUNTIME / "shims" / name for name in SHIMS]
    files += [lad / "Engine/requirements-lock.txt", lad / "Scripts/check_runtime.py"]
    return hashlib.sha256(b"".join(as_stored(path) for path in files)).hexdigest()[:16]


def environment(scratch):
    """What a child of LAD gets through the launch mapping: an explicit environment, and no more."""
    scratch.mkdir(parents=True, exist_ok=True)
    system = os.environ["SystemRoot"]
    return {"SystemRoot": system, "PATH": str(Path(system) / "System32"), "TEMP": str(scratch), "TMP": str(scratch),
            "TMPDIR": str(scratch), "HOME": str(scratch), "USERPROFILE": str(scratch),
            "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PIP_CONFIG_FILE": os.devnull,
            "MPLCONFIGDIR": str(scratch), "XDG_CACHE_HOME": str(scratch)}


def checked(command, **options):
    print("+ " + " ".join(str(part) for part in command), file=sys.stderr, flush=True)
    subprocess.run([str(part) for part in command], check=True, stdout=sys.stderr, **options)


def write_archive(expanded, archive, mtime):
    """A gzip-compressed tar of `expanded` whose bytes depend only on the files' names and content."""
    paths = sorted(expanded.rglob("*"), key=lambda path: path.relative_to(expanded).as_posix())
    with archive.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=6) as compressed, \
            tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as bundle:
        for path in paths:
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise RuntimeError(f"Payload contains something that is neither a file nor a directory: {path}")
            entry = tarfile.TarInfo(path.relative_to(expanded).as_posix())
            entry.mtime, entry.uid, entry.gid, entry.uname, entry.gname = mtime, 0, 0, "", ""
            if path.is_dir():
                entry.type, entry.mode = tarfile.DIRTYPE, 0o755
                bundle.addfile(entry)
            else:
                entry.size = path.stat().st_size
                entry.mode = 0o755 if path.suffix.lower() in (".exe", ".dll", ".pyd") else 0o644
                with path.open("rb") as stream:
                    bundle.addfile(entry, stream)


def prepare(lad, build, archive, keep_expanded=False):
    source = json.loads((RUNTIME / "runtime-source.json").read_text(encoding="utf-8"))
    theirs = json.loads((lad / "Engine/runtime-source.json").read_text())
    if (source["pythonVersion"], source["release"]) != (theirs["pythonVersion"], theirs["release"]):
        raise SystemExit("runtime-source.json names another Python than LAD's Engine/runtime-source.json: "
                         f"{source['pythonVersion']} of {source['release']}, LAD has {theirs['pythonVersion']} of {theirs['release']}")
    if digest(archive) != source[TRIPLE]["sha256"]:
        raise SystemExit(f"{archive}: not the standalone Python that runtime-source.json names.")
    lock = read_lock(lad)
    recipe = fingerprint(lad)
    destination = build / "payload"
    manifest_path = destination / "manifest.json"
    if manifest_path.exists():
        previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        if previous.get("buildFingerprint") == recipe and digest(destination / "payload.tar.gz") == previous.get("sha256"):
            return destination
    wheels = build / "wheels"
    fetch(lock, wheels)

    staging = build / "staging"
    if staging.exists():
        shutil.rmtree(staging)
    expanded = staging / "expanded"
    # The archive's top directory, python, is the interpreter's home. LAD looks
    # for python/bin/python3, so the home becomes python/bin (requirement 3).
    # Each member is unpacked where it belongs: renaming a directory of fresh
    # executables afterwards fails whenever a virus scanner is looking at one.
    home = expanded / "python/bin"
    home.mkdir(parents=True)

    def members(bundle):
        for member in bundle:
            if not (member.isfile() or member.isdir()) or not (member.name + "/").startswith("python/"):
                raise RuntimeError(f"Unexpected member of the standalone Python archive: {member.name}")
            if member.name != "python":
                member.name = member.name[len("python/"):]
                yield member

    with tarfile.open(archive) as bundle:
        bundle.extractall(home, members=members(bundle), filter="data")
    python = home / "python.exe"
    child = environment(staging / "scratch")

    requirements = staging / "requirements-win_amd64.txt"
    requirements.write_text("".join(f"{wheel['distribution']}=={wheel['version']} --hash=sha256:{wheel['sha256']}\n"
                                    for wheel in lock), encoding="utf-8")
    pip = [python, "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-cache-dir"]
    checked(pip + ["install", "--no-index", "--find-links", wheels, "--no-deps", "--require-hashes",
                   "--only-binary", ":all:", "--no-compile", "--no-warn-script-location",
                   "--requirement", requirements], env=child)
    checked(pip + ["check"], env=child)

    site = home / "Lib/site-packages"
    for name in SHIMS:
        if (site / name).exists():
            raise RuntimeError(f"A distribution already installs {name}; the shim would replace it.")
        (site / name).write_bytes(as_stored(RUNTIME / "shims" / name))
    shutil.copyfile(python, home / "python3.exe")

    supplied = supply_libraries(home)
    native_audit = audit_runtime(home, removable=REMOVABLE_PLUGINS)
    unused = sorted(set(supplied) - set(native_audit["homeLibraries"]))
    if unused:
        raise RuntimeError(f"Nothing imports {unused} any more; remove it from SUPPLIED_LIBRARIES.")
    # LAD's own check of a prepared runtime, run from a copy so that nothing is
    # written beside LAD's sources.
    check = staging / "check_runtime.py"
    shutil.copyfile(lad / "Scripts/check_runtime.py", check)
    checked([home / "python3.exe", "-I", "-B", check], env=child, cwd=staging / "scratch")

    for cache in list(expanded.rglob("__pycache__")):
        shutil.rmtree(cache)
    # pip writes launchers into Scripts that hold the path of the Python that
    # installed them. LAD uses `python -m` and a fresh venv; remove them all,
    # the ones the standalone build came with included (requirement 8).
    shutil.rmtree(home / "Scripts")
    (expanded / "requirements-lock.txt").write_bytes(as_stored(lad / "Engine/requirements-lock.txt"))
    wheel_hashes = {wheel["file"]: wheel["sha256"] for wheel in lock}
    (expanded / "wheel-hashes.json").write_text(json.dumps(wheel_hashes, indent=2) + "\n", encoding="utf-8", newline="\n")

    longest = max((path.relative_to(expanded).as_posix() for path in expanded.rglob("*")), key=len)
    payload = staging / "payload.tar.gz"
    print("writing payload.tar.gz", file=sys.stderr, flush=True)
    write_archive(expanded, payload, calendar.timegm(time.strptime(source["release"], "%Y%m%d")))
    payload_hash = digest(payload)
    # Different built bytes never share an installation path (as in LAD's own
    # script). The true platform is here because `architecture` cannot say it.
    # Short, for Windows' limit on a DLL's path (requirement 1).
    identifier = "py" + "".join(source["pythonVersion"].split(".")[:2]) + "-x64-" + payload_hash[:10]
    manifest = {
        "formatVersion": 1, "identifier": identifier,
        "architecture": "arm64",
        "architectureNote": "NOT TRUE. LAD accepts a payload only if this equals its constant hostArchitecture, "
                            "which is the literal \"arm64\". This payload is for Windows x64: see platform and nativeArchitecture.",
        "platform": "win_amd64", "nativeArchitecture": "x86_64",
        "pythonVersion": source["pythonVersion"], "archive": "payload.tar.gz", "sha256": payload_hash,
        "buildFingerprint": recipe,
        "requirementsSHA256": hashlib.sha256(as_stored(lad / "Engine/requirements-lock.txt")).hexdigest(),
        "wheelLockSHA256": hashlib.sha256(as_stored(RUNTIME / "runtime-wheels-win_amd64.json")).hexdigest(),
        "pythonSourceURL": source[TRIPLE]["url"], "pythonSourceSHA256": source[TRIPLE]["sha256"],
        "nativeAudit": native_audit, "excludedExternalToolPlugins": sorted(native_audit["removed"]),
        "suppliedLibraries": supplied,
        "shims": SHIMS, "longestPath": longest,
    }
    text = json.dumps(manifest, indent=2) + "\n"
    if len(text.encode()) > 65_536:
        raise RuntimeError("manifest.json is larger than LAD reads.")
    (staging / "manifest.json").write_text(text, encoding="utf-8", newline="\n")

    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir()
    for name in ("manifest.json", "payload.tar.gz"):
        (staging / name).replace(destination / name)
    if keep_expanded:
        expanded.replace(destination / "expanded")
    shutil.rmtree(staging)
    return destination


def alone(build):
    """Takes the build directory for this process, waiting for another build of it to end.

    Two builds of LAD that share a build directory (worktrees of the recipe
    linked to one) would otherwise clear each other's staging folder. The
    second finds the first's payload when its turn comes.
    """
    import msvcrt
    build.mkdir(parents=True, exist_ok=True)
    stream = (build / ".lock").open("a+b")
    said = False
    while True:
        try:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            return stream
        except OSError:
            if not said:
                print("another build of this directory is running; waiting for it", file=sys.stderr, flush=True)
                said = True
            time.sleep(2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--lad", required=True, type=Path, help="LAD's checkout (WinSwiftUI's Apps/LAD/Upstream); read only")
    parser.add_argument("--build", required=True, type=Path, help="the build directory (ignored by git)")
    parser.add_argument("--archive", required=True, type=Path, help="the standalone Python archive, already downloaded")
    parser.add_argument("--fetch-only", action="store_true", help="download and check the wheels, then stop")
    parser.add_argument("--keep-expanded", action="store_true", help="keep the unpacked tree beside the payload")
    arguments = parser.parse_args()
    held = alone(arguments.build.resolve())  # until the process ends
    if arguments.fetch_only:
        fetch(read_lock(arguments.lad.resolve()), arguments.build.resolve() / "wheels")
    else:
        print(prepare(arguments.lad.resolve(), arguments.build.resolve(), arguments.archive.resolve(), arguments.keep_expanded))
