"""Reject native images in the runtime that need something the payload and Windows do not have.

The Windows counterpart of LAD's Scripts/audit_runtime.py. That one reads each
Mach-O image's load commands and requires every library to resolve inside the
payload or in macOS itself. This one reads each PE image's import table and
requires every imported DLL to be one of:

  api set   a Windows API set (api-ms-win-*, ext-ms-*)
  beside    a file in the importing image's own directory
  home      a file beside the interpreter (python/bin), which is the process's
            application directory and so is searched for every load
  packaged  a file elsewhere in the payload. Wheels keep their libraries in a
            directory of their own (numpy.libs, vtkmodules, casadi) and add it to
            the search with os.add_dll_directory when the package is imported.
            Which directories serve such imports is reported, for review.
  windows   a file in System32 whose version resource names Windows itself as
            its product. A redistributable that happens to be installed there
            (msvcp140.dll, vcomp140.dll: Visual C++, not Windows) does not count:
            a user's machine need not have it.

Anything else is missing. Imports that are delay-loaded are held to the same
rule, as LAD holds weak libraries to it.

Every image must also be for x64. Launcher templates that pip carries for other
processors (data that pip copies, never loads) are the listed exception.

Usage: python -I audit_runtime.py <payload>\\python\\bin
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import fnmatch
import mmap
import os
from pathlib import Path
import struct

AMD64 = 0x8664
SUFFIXES = {".exe", ".dll", ".pyd"}
# pip's own launcher stubs for other processors: copied into Scripts when a
# console script is installed on such a machine, never loaded here.
FOREIGN_TEMPLATES = ["Lib/site-packages/pip/_vendor/distlib/*.exe"]


def read_image(path):
    """(machine, imports, delay-loaded imports) of a PE image, or None if the file is not one."""
    with path.open("rb") as stream:
        if stream.read(2) != b"MZ":
            return None
        data = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
    with data:
        header = struct.unpack_from("<I", data, 0x3C)[0]
        if data[header:header + 4] != b"PE\0\0":
            return None
        machine, section_count = struct.unpack_from("<HH", data, header + 4)
        optional_size = struct.unpack_from("<H", data, header + 20)[0]
        optional = header + 24
        magic = struct.unpack_from("<H", data, optional)[0]
        directories = optional + (112 if magic == 0x20B else 96)
        directory_count = struct.unpack_from("<I", data, directories - 4)[0]
        sections = [struct.unpack_from("<IIII", data, optional + optional_size + 40 * index + 8)
                    for index in range(section_count)]

        def offset(address):
            for virtual_size, virtual_address, raw_size, raw_pointer in sections:
                if virtual_address <= address < virtual_address + max(virtual_size, raw_size):
                    return address - virtual_address + raw_pointer
            raise RuntimeError(f"{path}: address {address:#x} is in no section")

        def name_at(address):
            start = offset(address)
            return data[start:data.find(b"\0", start)].decode("ascii")

        def table(index, entry_size, name_field):
            if index >= directory_count:
                return []
            address = struct.unpack_from("<I", data, directories + 8 * index)[0]
            names = []
            position = offset(address) if address else None
            while position is not None:
                name = struct.unpack_from("<I", data, position + name_field)[0]
                if not name:
                    break
                names.append(name_at(name))
                position += entry_size
            return names

        return machine, table(1, 20, 12), table(13, 32, 4)


def version_resource(path):
    """(file version as four numbers, ProductName) from a file's version resource; ((), '') if it has none."""
    version = ctypes.WinDLL("version", use_last_error=True)
    version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, wintypes.LPDWORD]
    version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
    version.VerQueryValueW.argtypes = [wintypes.LPCVOID, wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPVOID),
                                       ctypes.POINTER(wintypes.UINT)]
    size = version.GetFileVersionInfoSizeW(str(path), None)
    block = ctypes.create_string_buffer(size or 1)
    if not size or not version.GetFileVersionInfoW(str(path), 0, size, block):
        return (), ""
    value, length = wintypes.LPVOID(), wintypes.UINT()

    def query(key):
        return bool(version.VerQueryValueW(block, key, ctypes.byref(value), ctypes.byref(length))) and length.value

    number = ()
    if query("\\"):
        high, low = struct.unpack_from("<II", ctypes.string_at(value, 16), 8)   # VS_FIXEDFILEINFO.dwFileVersionMS, LS
        number = (high >> 16, high & 0xFFFF, low >> 16, low & 0xFFFF)
    product = ""
    if query("\\VarFileInfo\\Translation"):
        language, code_page = struct.unpack_from("<HH", ctypes.string_at(value, 4))
        if query(f"\\StringFileInfo\\{language:04x}{code_page:04x}\\ProductName"):
            product = ctypes.wstring_at(value, length.value).rstrip("\0")
    return number, product


def audit_runtime(home, removable=()):
    """Audit the interpreter home `home` (the payload's python/bin).

    `removable` is a list of patterns, relative to `home`, of optional plug-ins
    that may be deleted when they cannot load. An image with a missing import
    that matches one is removed and reported; any other is an error.
    """
    home = Path(home).resolve()
    system = Path(os.environ["SystemRoot"]) / "System32"
    images, foreign = {}, []
    for path in sorted(home.rglob("*")):
        if path.suffix.lower() in SUFFIXES and path.is_file():
            image = read_image(path)
            if image is None:
                continue
            relative = path.relative_to(home).as_posix()
            if image[0] != AMD64:
                if not any(fnmatch.fnmatch(relative, pattern) for pattern in FOREIGN_TEMPLATES):
                    raise RuntimeError(f"{relative} is not an x64 image (machine {image[0]:#x})")
                foreign.append(relative)
                continue
            images[path] = image
    packaged = {}
    for path in images:
        packaged.setdefault(path.name.lower(), []).append(path.parent)
    windows, serving, counts = {}, set(), dict.fromkeys(("api set", "beside", "home", "packaged", "windows"), 0)
    from_home = set()

    def resolve(owner, name):
        lower = name.lower()
        if lower.startswith(("api-ms-win-", "ext-ms-")):
            return "api set"
        if (owner.parent / name).is_file():
            return "beside"
        if (home / name).is_file():
            from_home.add(lower)
            return "home"
        if lower in packaged:
            serving.update(directory.relative_to(home).as_posix() for directory in packaged[lower])
            return "packaged"
        if lower not in windows:
            candidate = system / name
            windows[lower] = candidate.is_file() and "Windows" in version_resource(candidate)[1]
        return "windows" if windows[lower] else None

    missing = {}
    for path, (_, imports, delayed) in images.items():
        for name in imports + delayed:
            kind = resolve(path, name)
            if kind is None:
                missing.setdefault(path, []).append(name)
            else:
                counts[kind] += 1
    removed, errors = {}, []
    for path, names in missing.items():
        relative = path.relative_to(home).as_posix()
        if any(fnmatch.fnmatch(relative, pattern) for pattern in removable):
            removed[relative] = sorted(set(names))
        else:
            errors.append(f"{relative}: {', '.join(sorted(set(names)))}")
    if errors:
        raise RuntimeError("Native images import libraries that neither the payload nor Windows has:\n" + "\n".join(errors))
    if removed:
        # Nothing that stays may have needed what goes.
        gone = {Path(relative).name.lower() for relative in removed}
        for path, (_, imports, delayed) in images.items():
            relative = path.relative_to(home).as_posix()
            if relative not in removed and gone & {name.lower() for name in imports + delayed}:
                raise RuntimeError(f"{relative} imports a plug-in that cannot load: {sorted(gone)}")
        for relative in removed:
            (home / relative).unlink()
    return {"nativeImages": len(images) - len(removed), "architecture": "x86_64", "imports": counts,
            "packagedLibraryDirectories": sorted(serving), "homeLibraries": sorted(from_home),
            "windowsLibraries": sorted(name for name, found in windows.items() if found),
            "foreignLauncherTemplates": foreign, "removed": removed}


if __name__ == "__main__":
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("home", type=Path)
    print(json.dumps(audit_runtime(parser.parse_args().home), indent=2))
