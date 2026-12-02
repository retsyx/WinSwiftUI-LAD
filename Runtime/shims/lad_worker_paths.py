"""Paths between LAD, its Python processes and its agents, in the form each side reads.

On Windows LAD writes an absolute path as a Mac app does, /C:/Users/me/...
(WinSwiftUI's Docs/path-form.md): that is what its own checks expect, as on
a Mac. Python, the native libraries the worker hands paths to as text, and
the agents (Windows programs) cannot open that form: Win32 reads /C:/... as a
folder called C: at the root of the current drive, which cannot exist, since
: is not allowed in a name. The launcher converts what LAD passes as
arguments and environment; what LAD and these processes exchange inside
JSON, and what an agent-written program holds in its text, is converted
here. Neither LAD nor its engine can change; this is the one place that is
ours.

sitecustomize calls install() in LAD's worker (worker.py with LAD's script.sb
beside it) and install_agent_server() in LAD's agent server (agent_server.py
with agent-tools.json beside it), and nothing else in any other process.

1. In the worker, str(path) and os.fspath(path) of a Windows pathlib path use
   forward slashes: C:/Users/me/model.brep. Windows takes forward slashes in
   every file call, and so do the libraries the worker uses (LAD's engine
   tests pass this way). The drive letter stays at the front: that is what
   Python and the libraries open.

2. The worker's own JSON is written in LAD's form. The worker reports where
   it put its results, preview["brepPath"] = str((output / "model.brep").resolve()),
   and LAD compares that, character for character, with the path it built
   from the folder it gave the worker, /C:/.../model.brep. So json.dumps and
   json.dump called from the worker's own file write a string value that is
   an absolute drive path, C:/... or C:\\..., as /C:/..., with forward
   slashes, and a UNC path as //server/share/.... That is result.json,
   error.json and the replies of --serve. The libraries it loads are untouched.

3. Both processes read LAD's form, wherever Python takes a path: pathlib
   (Path("/C:/Users/me") is Path("C:/Users/me"), and Path("/C:") is the
   drive's root), open and io.open, and the os functions a program uses to
   reach a file (READING below). LAD hands the worker such paths inside JSON
   (--serve reads {"request": "/C:/...", "output": "/C:/..."} from its
   standard input), the agent server reads the paths of the images LAD renders
   for an agent from LAD's JSON, and a program an agent wrote may hold a path
   LAD gave it. Only a whole argument that is in LAD's form is read
   differently; read the usual way it could name nothing.

4. The agent server's JSON goes both ways. What it returns to the agent, its
   replies on standard output (its function reply), is written in Windows'
   form: every path in LAD's form in any string, the whole string or embedded
   in text, loses its first slash, by the launcher's rule for arguments
   (windows_form below). The agent opens those paths with its own Windows
   tools. What it passes LAD, the requests it writes for LAD's tools (its
   function call), gives a string value that is an absolute Windows drive
   path in LAD's form, as the worker's JSON does: an agent hands back the
   paths it was given, now in Windows' form, and LAD takes a path as absolute
   only if it starts with /.

What is exempt: a path in a device namespace, \\\\.\\pipe\\name or \\\\?\\C:\\..., keeps
its backslashes, and is never written in LAD's form. Windows documents
\\\\?\\ names as passed on unparsed; the FIFO LAD hands a prepared worker is a
\\\\.\\pipe\\ name, and it stays the text LAD gave. (On Windows 11 both
spellings of a pipe name opened the same pipe, so for pipes this is a
precaution.)

What it does not do: what os.path functions and os.getcwd() return is as it
always was; only pathlib's string changes, in the worker, because that is
what the worker reports. The native libraries are given what Python gives
them, and do not read LAD's form themselves.

pathlib itself keeps working on the string it has always had. Four members of
PureWindowsPath are replaced for 1., and tests/test_shims.py runs the same
battery of path operations with and without them and requires the same
answers:

  __str__, __fspath__   the two the worker's callers see
  _str_normcase         what equality, hashing and ordering compare: still the
                        backslash form, whichever slashes a string was cached
                        with. Without this, sorted() orders C:/a b before C:/a/b
                        where pathlib orders it after (measured on 3.14.10).
  full_match            matches against the string with pathlib's own separator.
                        Without this, full_match("*") matches a whole path.

For 3., PureWindowsPath.__init__ is given one (PurePath's, which it inherits
today, after the argument is read); WindowsPath inherits it, since Path has
none of its own on 3.14.
"""
import builtins
import functools
import io
import ntpath
import os
import pathlib
import re
import sys
import threading

# The functions of 3. that take a path as their first argument, or their first two.
READING = {
    os: ("open", "stat", "lstat", "listdir", "scandir", "mkdir", "makedirs", "remove", "unlink", "rmdir",
         "chdir", "access", "utime", "chmod"),
    ntpath: ("exists", "lexists", "isfile", "isdir", "islink", "getsize", "getmtime", "abspath", "realpath"),
}
READING_TWO = {os: ("rename", "replace")}


def read_mac_form(text):
    """A path in a Mac app's form, /C:/... or /C:\\... or /C:, as the drive path it names; any other text as it is."""
    if (len(text) >= 3 and text[0] == "/" and text[1].isascii() and text[1].isalpha() and text[2] == ":"
            and (len(text) == 3 or text[3] in "/\\")):
        return text[1:] + ("/" if len(text) == 3 else "")
    return text


def mac_form(text):
    """An absolute drive or UNC path in a Mac app's form, /C:/...; any other text as it is."""
    if len(text) >= 3 and text[0].isascii() and text[0].isalpha() and text[1] == ":" and text[2] in "/\\":
        return "/" + text.replace("\\", "/")
    if text.startswith("\\\\") and not text.startswith(("\\\\?\\", "\\\\.\\")):
        return text.replace("\\", "/")
    return text


# A path in a Mac app's form embedded in a text: /X: (or JSON's \/X:) followed by a separator or the
# end, at the start or after whitespace, a quote, =, a comma, an opening bracket or a colon. The
# same rule as WinSwiftUI's launcher (_wsuWin32Text, Sources/Darwin/PathForm.swift).
# The path's own separator is taken with it, so that it cannot start another after the drive's colon.
_EMBEDDED = re.compile(r"""(?<![^ \t\n\v\f\r"'=,(\[{:])(?:\\/|/)([A-Za-z]):(\\/|/|\\|\Z)""")


def windows_form(text):
    """A text with every path in a Mac app's form in it without its first slash; /X: at the end becomes X:/."""
    return _EMBEDDED.sub(lambda match: match.group(1) + ":" + (match.group(2) or "/"), text)


def _each_string(value, change):
    """A JSON value with change applied to every string in it. Keys are left alone."""
    if isinstance(value, str):
        return change(value)
    if isinstance(value, dict):
        return {key: _each_string(item, change) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_each_string(item, change) for item in value]
    return value


def install_reading():
    """pathlib, open, io.open and the os functions of READING read a path in a Mac app's form (3. above)."""
    windows = pathlib.PureWindowsPath
    if getattr(windows, "_lad_reads_mac_form", False):
        return
    initialize = pathlib.PurePath.__init__

    def __init__(self, *args):
        initialize(self, *(read_mac_form(arg) if isinstance(arg, str) else arg for arg in args))

    windows.__init__ = __init__
    windows._lad_reads_mac_form = True

    def reading(function, count):
        @functools.wraps(function)
        def read(*args, **kwargs):
            if args:
                args = tuple(read_mac_form(arg) if index < count and isinstance(arg, str) else arg
                             for index, arg in enumerate(args))
            return function(*args, **kwargs)
        return read

    opened = reading(builtins.open, 1)
    builtins.open = io.open = opened
    for count, table in ((1, READING), (2, READING_TWO)):
        for module, names in table.items():
            for name in names:
                setattr(module, name, reading(getattr(module, name), count))


def install(worker=None):
    """In LAD's worker: 1., 3., and, given the worker's own file, 2."""
    install_reading()
    _install_forward_slashes()
    if worker is not None:
        _install_json(worker, lambda function: lambda value: _each_string(value, mac_form))


def install_agent_server(server):
    """In LAD's agent server: 3., and 4. for the server's own file."""
    install_reading()
    writers = {"reply": lambda value: _each_string(value, windows_form),
               "call": lambda value: _each_string(value, mac_form)}
    _install_json(server, writers.get)


def _install_forward_slashes():
    windows = pathlib.PureWindowsPath
    if getattr(windows, "_lad_foundation_form", False):
        return
    native = pathlib.PurePath.__str__
    full_match = pathlib.PurePath.full_match
    inside = threading.local()

    def __str__(self):
        text = native(self)
        if getattr(inside, "pathlib", False):
            return text.replace("/", "\\")
        return text if text.startswith(("\\\\.\\", "\\\\?\\")) else text.replace("\\", "/")

    def _str_normcase(self):
        try:
            return self._str_normcase_cached
        except AttributeError:
            # iterdir and glob make a child's string from its parent's, so a cached string can hold either slash.
            self._str_normcase_cached = native(self).replace("/", "\\").lower()
            return self._str_normcase_cached

    def _full_match(self, pattern, *, case_sensitive=None):
        inside.pathlib = True
        try:
            return full_match(self, pattern, case_sensitive=case_sensitive)
        finally:
            inside.pathlib = False

    _full_match.__name__ = _full_match.__qualname__ = "full_match"
    windows.__str__ = windows.__fspath__ = __str__
    windows._str_normcase = property(_str_normcase)
    windows.full_match = _full_match
    windows._lad_foundation_form = True


def _install_json(own_file, change_for):
    """json.dumps and json.dump called from own_file apply change_for(caller's function name), if it gives one."""
    import json
    if getattr(json, "_lad_paths", False):
        return
    own = os.path.normcase(os.path.abspath(own_file))
    seen = {}

    def change(obj):
        # The caller of json.dumps or json.dump: two frames up from here.
        code = sys._getframe(2).f_code
        if code.co_filename not in seen:
            seen[code.co_filename] = os.path.normcase(os.path.abspath(code.co_filename)) == own
        transform = change_for(code.co_name) if seen[code.co_filename] else None
        return transform(obj) if transform else obj

    dumps, dump = json.dumps, json.dump

    def paths_dumps(obj, *args, **kwargs):
        return dumps(change(obj), *args, **kwargs)

    def paths_dump(obj, fp, *args, **kwargs):
        return dump(change(obj), fp, *args, **kwargs)

    for replacement, original in ((paths_dumps, dumps), (paths_dump, dump)):
        replacement.__name__, replacement.__qualname__ = original.__name__, original.__qualname__
        replacement.__doc__, replacement.__module__ = original.__doc__, original.__module__
    json.dumps, json.dump = paths_dumps, paths_dump
    json._lad_paths = True
