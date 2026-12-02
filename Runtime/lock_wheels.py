"""Write runtime-wheels-win_amd64.json: the Windows x64 wheel of every distribution LAD pins.

Run once per change of LAD's requirements-lock.txt, by a person who then reads
the difference and commits it. The build never runs this; it only trusts the
committed file.

For each `name==version` line of LAD's lock this asks PyPI's JSON API
(https://pypi.org/pypi/<name>/<version>/json) for that release's files, takes
the one wheel that CPython 3.14 on Windows x64 installs, and records its file
name, its URL and the SHA-256 that PyPI publishes for that exact file. Nothing
is downloaded and no hash is computed here: the build downloads each file and
refuses it unless its bytes have the recorded hash.

A pure-Python wheel is the same file LAD installs on macOS, so its hash must
equal the one in LAD's own runtime-wheels-arm64.json. That is checked here: it
ties this lock to LAD's for every file the two platforms share.

A distribution with no Windows x64 wheel at the pinned version is an error. No
other version is ever substituted.

Usage: python -I lock_wheels.py <LAD checkout> [--output FILE]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import urllib.request

PYTHON_MINOR = 14
PLATFORM = "win_amd64"


def rank(file_name):
    """How well a wheel fits CPython 3.14 on Windows x64: lower is better, None is unusable."""
    parts = file_name[:-len(".whl")].split("-")
    if not file_name.endswith(".whl") or len(parts) not in (5, 6):
        return None
    pythons, abis, platforms = (set(part.split(".")) for part in parts[-3:])
    if PLATFORM in platforms:
        if f"cp3{PYTHON_MINOR}" in pythons and f"cp3{PYTHON_MINOR}" in abis:
            return 0
        # A stable-ABI wheel built for an earlier CPython 3 serves every later one.
        if "abi3" in abis and any(re.fullmatch(r"cp3(\d+)", tag) and int(tag[3:]) <= PYTHON_MINOR for tag in pythons):
            return 1
        if "none" in abis and pythons & {"py3", f"cp3{PYTHON_MINOR}"}:
            return 2
    if "any" in platforms and "none" in abis and "py3" in pythons:
        return 3
    return None


def normalized(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def lock(lad):
    requirements = (lad / "Engine/requirements-lock.txt").read_text().split()
    theirs = json.loads((lad / "Engine/runtime-wheels-arm64.json").read_text())
    wheels, missing = [], []
    for requirement in requirements:
        name, version = requirement.split("==")
        with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=60) as response:
            release = json.load(response)
        if release["info"]["version"] != version or normalized(release["info"]["name"]) != normalized(name):
            raise SystemExit(f"PyPI answered for {release['info']['name']} {release['info']['version']}, not {requirement}")
        candidates = sorted((rank(file["filename"]), file["filename"], file) for file in release["urls"]
                            if file["packagetype"] == "bdist_wheel" and not file.get("yanked")
                            and rank(file["filename"]) is not None)
        if not candidates:
            missing.append(requirement)
            continue
        best, file_name, file = candidates[0]
        if len(candidates) > 1 and candidates[1][0] == best:
            raise SystemExit(f"{requirement}: more than one equally fitting wheel: {file_name}, {candidates[1][1]}")
        if not file["url"].startswith("https://files.pythonhosted.org/packages/"):
            raise SystemExit(f"{requirement}: {file_name} is not served from PyPI's file host: {file['url']}")
        digest = file["digests"]["sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise SystemExit(f"{requirement}: PyPI published no SHA-256 for {file_name}")
        if best == 3 and theirs.get(file_name) != digest:
            raise SystemExit(f"{requirement}: {file_name} is pure Python, but LAD's lock for macOS has "
                             f"{theirs.get(file_name)} and PyPI publishes {digest}")
        wheels.append({"distribution": name, "version": version, "file": file_name, "sha256": digest,
                       "url": file["url"], "shared": best == 3})
    if missing:
        raise SystemExit("No Windows x64 wheel for CPython 3.14 at the pinned version: " + ", ".join(missing))
    return wheels


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("lad", type=Path, help="LAD's checkout (WinSwiftUI's Apps/LAD/Upstream)")
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("runtime-wheels-win_amd64.json"))
    arguments = parser.parse_args()
    wheels = lock(arguments.lad)
    document = {
        "comment": [
            "Every distribution of LAD's Engine/requirements-lock.txt, at the same version, as the wheel that",
            "CPython 3.14 on Windows x64 installs. Written by lock_wheels.py from PyPI's JSON API; sha256 is",
            "the digest PyPI publishes for that exact file. 'shared' marks a pure-Python wheel, which is the",
            "same file, with the same hash, as in LAD's own runtime-wheels-arm64.json.",
        ],
        "platform": PLATFORM,
        "python": f"cp3{PYTHON_MINOR}",
        "wheels": wheels,
    }
    arguments.output.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8", newline="\n")
    shared = sum(wheel["shared"] for wheel in wheels)
    print(f"{len(wheels)} wheels: {len(wheels) - shared} for {PLATFORM}, {shared} shared with macOS", file=sys.stderr)
