"""What LAD's agent server (Engine/agent_server.py) uses of macOS that Windows Python lacks.

The agent server reaches the task workspace only through directory
descriptors, so that a symbolic link planted in the workspace is never
followed; it waits with kqueue; and it and the app each hold a flock by which
the other sees that it is still there. Windows Python has none of it: os.open
cannot open a directory, refuses dir_fd, and has no O_DIRECTORY or O_NOFOLLOW;
select has no kqueue; there is no fcntl.

Windows itself has it, so this is the real behaviour and not an approximation,
but for the last line, which is polled:

  os.open(name, flags, dir_fd=fd)      NtCreateFile relative to the directory's
                                       handle, which is what openat is.
  O_DIRECTORY                          the open fails unless it is a directory.
  O_NOFOLLOW                           the link itself is opened and then
                                       refused (ELOOP), junctions included.
  os.replace(.., src_dir_fd, dst_dir_fd)   a rename by handle, relative to the
                                       destination directory's handle.
  os.unlink(name, dir_fd=fd)           delete-on-close of a handle opened
                                       relative to the directory's.
  kqueue, EVFILT_VNODE / NOTE_WRITE    a change notification on the directory
     on a directory descriptor         (an entry added, removed or renamed).
  kqueue, EVFILT_PROC / NOTE_EXIT      a wait on the process's handle.
  kqueue, EVFILT_READ on a pipe        a read of no bytes on a thread of its
                                       own, which ends when there is something
                                       to read: see _PipeWatch.
  fcntl.flock                          the locks of WinSwiftUI's flock, which
                                       the app takes: see flock.
  kqueue, EVFILT_VNODE / NOTE_FUNLOCK  a look at the lock twice a second, while
     on a directory descriptor         somebody waits: see _LockWatch.

A directory descriptor is an ordinary C runtime descriptor over the directory's
handle, so os.close and os.fstat work on it unchanged.

What differs from macOS:

  * O_CLOEXEC is Windows' O_NOINHERIT, which says the same thing. O_NONBLOCK is
    0: it matters when opening a FIFO, and the Windows file system has none.
  * A new file takes its access list from its directory. The mode argument
    only decides the read-only attribute, as in Windows Python's own os.open.
  * agent_server waits for the exit of os.getppid(). On Windows that number
    outlives its process and can be given to another, and when Python is
    started through a venv it is CPython's redirector, not the agent. The PROC
    filter accounts for both: see _process.
  * Only the kqueue filters above exist. Anything else raises
    NotImplementedError naming what was asked for.
  * A flock on a directory lasts until LOCK_UN or the end of the process.
    Closing the descriptor does not end it; the agent server unlocks first.

sitecustomize makes these reachable: it shows the names, and the module fcntl,
to agent_server.py alone, and passes os.open, os.replace and os.unlink here
only when they are given a directory descriptor or one of the two flags.
"""
import ctypes
from ctypes import wintypes
import errno
import msvcrt
import os
import stat
import struct
import sys
import threading
import time
import types

O_DIRECTORY = 0x01000000
O_NOFOLLOW = 0x02000000
O_CLOEXEC = os.O_NOINHERIT
O_NONBLOCK = 0

KQ_FILTER_READ, KQ_FILTER_VNODE, KQ_FILTER_PROC = -1, -4, -5
KQ_EV_ADD, KQ_EV_DELETE, KQ_EV_ONESHOT, KQ_EV_CLEAR, KQ_EV_EOF = 0x1, 0x2, 0x10, 0x20, 0x8000
KQ_NOTE_WRITE, KQ_NOTE_FUNLOCK, KQ_NOTE_EXIT = 0x2, 0x100, 0x80000000
LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8

_FILE_READ = 0x00120089                 # FILE_GENERIC_READ
_FILE_WRITE = 0x00120196                # FILE_GENERIC_WRITE | FILE_READ_ATTRIBUTES, which fstat needs
_DELETE = 0x00110000                    # DELETE | SYNCHRONIZE
_SHARE_ALL = 0x7
_FILE_OPEN, _FILE_CREATE, _FILE_OPEN_IF, _FILE_OVERWRITE, _FILE_OVERWRITE_IF = 1, 2, 3, 4, 5
_DIRECTORY_FILE, _SYNCHRONOUS, _NON_DIRECTORY_FILE = 0x1, 0x20, 0x40
_DELETE_ON_CLOSE, _OPEN_REPARSE_POINT = 0x1000, 0x200000
_ATTRIBUTE_READONLY, _ATTRIBUTE_NORMAL, _ATTRIBUTE_REPARSE_POINT = 0x1, 0x80, 0x400
_NAME_SURROGATE = 0x20000000            # a reparse point that stands for another name: a link or a junction
_NOTIFY_NAMES = 0x3                     # FILE_NOTIFY_CHANGE_FILE_NAME | FILE_NOTIFY_CHANGE_DIR_NAME
_SYNCHRONIZE, _QUERY_LIMITED = 0x00100000, 0x1000   # the second is PROCESS_QUERY_LIMITED_INFORMATION
_WAIT_FAILED, _INFINITE = 0xFFFFFFFF, 0xFFFFFFFF
_LOCK_LOOK = 500                        # milliseconds between two looks at a watched lock
_LOCK_OFFSET = 0x7FFFFFFF00000000       # OpenFile.lockOffset in WinSwiftUI's Sources/Darwin/Locks.swift
_LOCK_FAIL_IMMEDIATELY, _LOCK_EXCLUSIVE = 0x1, 0x2
# Any user may hold a lock's marker beside its maker, and do no more with it.
_MARKER_SECURITY = "D:(A;;0x1F0003;;;OW)(A;;0x1F0003;;;SY)(A;;0x100000;;;WD)"
_MANUAL_RESET, _EVENT_ALL_ACCESS = 0x1, 0x1F0003
_INVALID_HANDLE = wintypes.HANDLE(-1).value


class _UnicodeString(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", wintypes.LPCWSTR)]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [("Length", wintypes.ULONG), ("RootDirectory", wintypes.HANDLE),
                ("ObjectName", ctypes.POINTER(_UnicodeString)), ("Attributes", wintypes.ULONG),
                ("SecurityDescriptor", wintypes.LPVOID), ("SecurityQualityOfService", wintypes.LPVOID)]


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_void_p)]


class _AttributeTag(ctypes.Structure):
    _fields_ = [("FileAttributes", wintypes.DWORD), ("ReparseTag", wintypes.DWORD)]


class _FileId(ctypes.Structure):   # FILE_ID_INFO
    _fields_ = [("VolumeSerialNumber", ctypes.c_uint64), ("FileId", ctypes.c_ubyte * 16)]


class _FileInformation(ctypes.Structure):   # BY_HANDLE_FILE_INFORMATION
    _fields_ = [("AttributesAndTimes", wintypes.DWORD * 7), ("VolumeSerialNumber", wintypes.DWORD),
                ("SizeAndLinks", wintypes.DWORD * 3), ("FileIndexHigh", wintypes.DWORD), ("FileIndexLow", wintypes.DWORD)]


class _Overlapped(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p), ("Offset", wintypes.DWORD),
                ("OffsetHigh", wintypes.DWORD), ("Event", wintypes.HANDLE)]


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("Length", wintypes.DWORD), ("SecurityDescriptor", wintypes.LPVOID), ("InheritHandle", wintypes.BOOL)]


_ntdll = ctypes.WinDLL("ntdll")
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_ntdll.NtCreateFile.restype = _ntdll.NtSetInformationFile.restype = ctypes.c_long
_ntdll.NtCreateFile.argtypes = [
    ctypes.POINTER(wintypes.HANDLE), wintypes.ULONG, ctypes.POINTER(_ObjectAttributes), ctypes.POINTER(_IoStatusBlock),
    wintypes.LPVOID, wintypes.ULONG, wintypes.ULONG, wintypes.ULONG, wintypes.ULONG, wintypes.LPVOID, wintypes.ULONG]
_ntdll.NtSetInformationFile.argtypes = [wintypes.HANDLE, ctypes.POINTER(_IoStatusBlock), wintypes.LPVOID,
                                        wintypes.ULONG, ctypes.c_int]
_ntdll.RtlNtStatusToDosError.argtypes = [ctypes.c_long]
_ntdll.RtlNtStatusToDosError.restype = wintypes.ULONG
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
_kernel32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
_kernel32.FindFirstChangeNotificationW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL, wintypes.DWORD]
_kernel32.FindFirstChangeNotificationW.restype = wintypes.HANDLE
_kernel32.FindNextChangeNotification.argtypes = _kernel32.FindCloseChangeNotification.argtypes = [wintypes.HANDLE]
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
_kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
_ntdll.NtQueryInformationProcess.restype = ctypes.c_long
_ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p]
_kernel32.WaitForMultipleObjects.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD]
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.WaitForMultipleObjects.restype = _kernel32.WaitForSingleObject.restype = wintypes.DWORD
_kernel32.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_FileInformation)]
_kernel32.LockFileEx.argtypes = [wintypes.HANDLE] + [wintypes.DWORD] * 4 + [ctypes.POINTER(_Overlapped)]
_kernel32.UnlockFileEx.argtypes = [wintypes.HANDLE] + [wintypes.DWORD] * 3 + [ctypes.POINTER(_Overlapped)]
_kernel32.CreateEventExW.argtypes = [ctypes.POINTER(_SecurityAttributes), wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
_kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateEventExW.restype = _kernel32.OpenEventW.restype = wintypes.HANDLE
_kernel32.SetEvent.argtypes = _kernel32.ResetEvent.argtypes = [wintypes.HANDLE]
_kernel32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
_kernel32.PeekNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD] + [ctypes.POINTER(wintypes.DWORD)] * 3
_kernel32.LocalFree.argtypes = [wintypes.LPVOID]
_advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID), wintypes.LPVOID]


def _failure(status, path):
    error = ctypes.WinError(_ntdll.RtlNtStatusToDosError(status))
    error.filename = os.fspath(path)
    return error


def _name(path, dir_fd):
    """(root handle, name) as NtCreateFile takes them: relative to a directory, or a full NT path."""
    name = os.fsdecode(path)
    if dir_fd is not None:
        return msvcrt.get_osfhandle(dir_fd), name.replace("/", "\\")
    name = os.path.abspath(name)
    if name.startswith(("\\\\?\\", "\\\\.\\")):
        return None, "\\??\\" + name[4:]
    if name.startswith("\\\\"):
        return None, "\\??\\UNC\\" + name[2:]
    return None, "\\??\\" + name


def _handle(path, dir_fd, access, disposition, options, attributes=_ATTRIBUTE_NORMAL):
    root, name = _name(path, dir_fd)
    size = len(name.encode("utf-16-le"))
    text = _UnicodeString(size, size, name)
    attribute = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), root, ctypes.pointer(text), 0, None, None)
    handle = wintypes.HANDLE()
    status = _ntdll.NtCreateFile(ctypes.byref(handle), access, ctypes.byref(attribute), ctypes.byref(_IoStatusBlock()),
                                 None, attributes, _SHARE_ALL, disposition, options | _SYNCHRONOUS, None, 0)
    if status < 0:
        raise _failure(status, path)
    return handle.value


def open(path, flags, mode=0o777, *, dir_fd=None):
    if flags & 3 == 3:
        raise OSError(errno.EINVAL, "Invalid argument", os.fspath(path))
    access = (_FILE_READ, _FILE_WRITE, _FILE_READ | _FILE_WRITE)[flags & 3]
    create, exclusive, truncate = flags & os.O_CREAT, flags & os.O_EXCL, flags & os.O_TRUNC
    disposition = (_FILE_CREATE if create and exclusive else _FILE_OVERWRITE_IF if create and truncate
                   else _FILE_OPEN_IF if create else _FILE_OVERWRITE if truncate else _FILE_OPEN)
    options = (_DIRECTORY_FILE if flags & O_DIRECTORY else 0) | (_OPEN_REPARSE_POINT if flags & O_NOFOLLOW else 0)
    handle = _handle(path, dir_fd, access, disposition, options,
                     _ATTRIBUTE_NORMAL if mode & 0o200 else _ATTRIBUTE_READONLY)
    try:
        if flags & O_NOFOLLOW:
            tag = _AttributeTag()
            if not _kernel32.GetFileInformationByHandleEx(handle, 9, ctypes.byref(tag), ctypes.sizeof(tag)):
                raise ctypes.WinError(ctypes.get_last_error())
            if tag.FileAttributes & _ATTRIBUTE_REPARSE_POINT and tag.ReparseTag & _NAME_SURROGATE:
                raise OSError(errno.ELOOP, "Too many levels of symbolic links", os.fspath(path))
        return msvcrt.open_osfhandle(handle, os.O_NOINHERIT | (flags & os.O_APPEND))
    except BaseException:
        _kernel32.CloseHandle(handle)
        raise


def replace(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
    root, name = _name(dst, dst_dir_fd)
    encoded = name.encode("utf-16-le")
    # FILE_RENAME_INFORMATION: ReplaceIfExists, RootDirectory, FileNameLength, FileName.
    information = struct.pack("<B7xQI", True, root or 0, len(encoded)) + encoded
    # The link itself is renamed, never what it points to, as rename(2) does.
    handle = _handle(src, src_dir_fd, _DELETE, _FILE_OPEN, _OPEN_REPARSE_POINT)
    try:
        status = _ntdll.NtSetInformationFile(handle, ctypes.byref(_IoStatusBlock()), information, len(information), 10)
    finally:
        _kernel32.CloseHandle(handle)
    if status < 0:
        raise _failure(status, src)


def unlink(path, *, dir_fd=None):
    _kernel32.CloseHandle(_handle(path, dir_fd, _DELETE, _FILE_OPEN,
                                  _OPEN_REPARSE_POINT | _NON_DIRECTORY_FILE | _DELETE_ON_CLOSE))


def _open_process(pid):
    handle = _kernel32.OpenProcess(_SYNCHRONIZE | _QUERY_LIMITED, False, pid)
    if not handle:
        code = ctypes.get_last_error()
        # 87, an invalid parameter, is how OpenProcess says that no process has this number.
        raise ProcessLookupError(errno.ESRCH, "No such process") if code == 87 else ctypes.WinError(code)
    return handle


def _created(handle):
    times = (ctypes.c_uint64 * 4)()
    if not _kernel32.GetProcessTimes(handle, *(ctypes.byref(times, 8 * index) for index in range(4))):
        raise ctypes.WinError(ctypes.get_last_error())
    return times[0]


def _process(pid):
    """A handle to wait on for the exit of process `pid`.

    A venv's python.exe on Windows is CPython's redirector: it starts the real
    interpreter and waits for it, so it never exits first. When agent_server
    asks about its parent and the parent is that redirector, the process it
    means is the one that started the redirector: the agent.
    """
    handle = _open_process(pid)
    if pid != os.getppid():
        return handle
    try:
        # os.getppid() names whoever started this process even after it has gone
        # and its number has been given to another. A parent is never the younger.
        if _created(handle) > _created(wintypes.HANDLE(-1)):
            raise ProcessLookupError(errno.ESRCH, "No such process")
        image, size = ctypes.create_unicode_buffer(32_768), wintypes.DWORD(32_768)
        if (sys.executable == sys._base_executable
                or not _kernel32.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size))
                or os.path.normcase(image.value) != os.path.normcase(os.path.abspath(sys.executable))):
            return handle
        basic = (ctypes.c_void_p * 6)()   # PROCESS_BASIC_INFORMATION; the last field is the parent's number
        if _ntdll.NtQueryInformationProcess(handle, 0, basic, ctypes.sizeof(basic), None) < 0:
            return handle
        starter = _open_process(basic[5] or 0)
        if _created(starter) > _created(handle):
            # The number has been given to a younger process: the starter has gone.
            _kernel32.CloseHandle(starter)
            raise ProcessLookupError(errno.ESRCH, "No such process")
    except BaseException:
        _kernel32.CloseHandle(handle)
        raise
    _kernel32.CloseHandle(handle)
    return starter


def _lock_names(handle):
    """(shared, exclusive), the names of the markers of a file's locks, or None if the file has no identity.

    This is LockMarker.names(for:) in WinSwiftUI's Sources/Darwin/Locks.swift, and must agree with it to the letter.
    """
    wide, narrow = _FileId(), _FileInformation()
    if _kernel32.GetFileInformationByHandleEx(handle, 18, ctypes.byref(wide), ctypes.sizeof(wide)):   # FileIdInfo
        volume, identifier = wide.VolumeSerialNumber, bytes(wide.FileId)
    elif _kernel32.GetFileInformationByHandle(handle, ctypes.byref(narrow)):
        volume = narrow.VolumeSerialNumber
        identifier = (narrow.FileIndexHigh << 32 | narrow.FileIndexLow).to_bytes(8, "little")
    else:
        raise ctypes.WinError(ctypes.get_last_error())
    if not any(identifier):
        return None
    stem = f"Global\\WSU.flock.{volume:x}.{identifier[::-1].hex()}"
    return stem + ".shared", stem + ".exclusive"


def _marked(name):
    """Whether somebody holds the marker of this name; None if Windows does not say."""
    marker = _kernel32.OpenEventW(_SYNCHRONIZE, False, name)
    if marker:
        _kernel32.CloseHandle(marker)
        return True
    # 2 is not found. A denied access (5) and a name an object of another kind has (6) are something that is there.
    return {2: False, 5: True, 6: True}.get(ctypes.get_last_error())


def _mark(name):
    """(a handle that holds the marker of this name, whether somebody held it already)."""
    descriptor = wintypes.LPVOID()
    if not _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(_MARKER_SECURITY, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        security = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
        marker = _kernel32.CreateEventExW(ctypes.byref(security), name, _MANUAL_RESET, _SYNCHRONIZE)
        code = ctypes.get_last_error()
    finally:
        _kernel32.LocalFree(descriptor)
    if not marker:
        raise ctypes.WinError(code)
    return marker, code == 183   # ERROR_ALREADY_EXISTS


_directory_locks = {}   # a directory's descriptor -> (LOCK_SH or LOCK_EX, the handle on its marker)


def _try_directory(descriptor, names, kind):
    """Takes a lock on a directory; False if another is in the way.

    Windows locks no bytes of a directory, so the marker is the whole lock. Nothing arbitrates between two that ask
    at the same moment, so each makes its own marker first and looks for the other kind after: they may both be
    refused, and are never both let in.
    """
    shared, exclusive = names
    if _marked(exclusive):
        return False
    own, other = (exclusive, shared) if kind == LOCK_EX else (shared, exclusive)
    marker, existed = _mark(own)
    conflict = True if existed and kind == LOCK_EX else _marked(other)
    if conflict is False:
        _directory_locks[descriptor] = kind, marker
        return True
    _kernel32.CloseHandle(marker)
    if conflict is None:
        raise OSError(errno.ENOLCK, "No locks available")
    return False


def _try_file(handle, names, kind, wait):
    """Takes a lock on a file; False if another is in the way. With `wait`, the system waits for its byte."""
    place = _Overlapped(Offset=_LOCK_OFFSET & 0xFFFFFFFF, OffsetHigh=_LOCK_OFFSET >> 32)
    flags = (_LOCK_EXCLUSIVE if kind == LOCK_EX else 0) | (0 if wait else _LOCK_FAIL_IMMEDIATELY)
    if not _kernel32.LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(place)):
        code = ctypes.get_last_error()
        if code in (33, 997):   # ERROR_LOCK_VIOLATION, ERROR_IO_PENDING
            return False
        raise ctypes.WinError(code)
    # The byte is ours, so whoever holds a marker was given it by a process that has let go or gone: it counts.
    if names and (_marked(names[1]) or kind == LOCK_EX and _marked(names[0])):
        _unlock_file(handle)
        return False
    return True


def _unlock_file(handle):
    place = _Overlapped(Offset=_LOCK_OFFSET & 0xFFFFFFFF, OffsetHigh=_LOCK_OFFSET >> 32)
    _kernel32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(place))   # that it was not locked is no error


def flock(descriptor, operation):
    """flock(2), sharing its locks with WinSwiftUI's flock, which takes the app's (its Docs/darwin-descriptors.md).

    There a lock on a file is a byte locked far beyond the file's end, which the system arbitrates and lets go of with
    the descriptor or the process, and a marker, a named kernel object that a child process can be given. A lock taken
    here heeds both and has the byte alone, which is all that a process which starts no children needs. A lock on a
    directory is the marker alone, on both sides: see _try_directory.

    As with BSD's flock, a lock held through the descriptor is let go of before one of another kind is taken.
    """
    descriptor = descriptor if isinstance(descriptor, int) else descriptor.fileno()
    kind, wait = operation & ~LOCK_NB, not operation & LOCK_NB
    if kind not in (LOCK_SH, LOCK_EX, LOCK_UN):
        raise OSError(errno.EINVAL, "Invalid argument")
    mode = os.fstat(descriptor).st_mode
    directory = stat.S_ISDIR(mode)
    if not directory and not stat.S_ISREG(mode):
        raise OSError(errno.ENOTSUP, "Operation not supported")
    handle = msvcrt.get_osfhandle(descriptor)
    if directory:
        held, marker = _directory_locks.get(descriptor, (LOCK_UN, None))
        if held == kind:
            return
        if marker:
            del _directory_locks[descriptor]
            _kernel32.CloseHandle(marker)
    else:
        _unlock_file(handle)
    if kind == LOCK_UN:
        return
    names = _lock_names(handle)
    if directory and not names:
        raise OSError(errno.ENOLCK, "No locks available")
    pause = 0.001
    while not (_try_directory(descriptor, names, kind) if directory else _try_file(handle, names, kind, wait)):
        if not wait:
            raise OSError(errno.EWOULDBLOCK, "Resource temporarily unavailable")
        # The end of a marker cannot be waited for, so it is looked for again.
        time.sleep(pause)
        pause = min(pause * 1.1, 0.01)


# What `import fcntl` gives agent_server.py: see sitecustomize.
fcntl = types.ModuleType("fcntl", "What LAD's agent server uses of fcntl.")
fcntl.flock, fcntl.LOCK_SH, fcntl.LOCK_EX, fcntl.LOCK_NB, fcntl.LOCK_UN = flock, LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN


class kevent:
    def __init__(self, ident, filter=KQ_FILTER_READ, flags=KQ_EV_ADD, fflags=0, data=0, udata=0):
        self.ident = ident if isinstance(ident, int) else ident.fileno()
        self.filter, self.flags, self.fflags, self.data, self.udata = filter, flags, fflags, data, udata

    def __repr__(self):
        return f"<lad_agent_posix.kevent ident={self.ident} filter={self.filter} flags={self.flags:#x} fflags={self.fflags:#x}>"


def _signaled(handle):
    result = _kernel32.WaitForSingleObject(handle, 0)
    if result == _WAIT_FAILED:
        raise ctypes.WinError(ctypes.get_last_error())
    return result == 0


# What kqueue watches, one class for each kind. `handles` are signaled when look() may have something to say, and
# `every` is the number of milliseconds after which to call it anyway. look() never waits: it returns what has happened
# as an event's (flags, fflags, data), or None.

class _ChangeWatch:
    """NOTE_WRITE on a directory: an entry was added, removed or renamed."""
    every = _INFINITE

    def __init__(self, descriptor):
        path = ctypes.create_unicode_buffer(32_768)
        if not _kernel32.GetFinalPathNameByHandleW(msvcrt.get_osfhandle(descriptor), path, len(path), 0):
            raise ctypes.WinError(ctypes.get_last_error())
        handle = _kernel32.FindFirstChangeNotificationW(path.value, False, _NOTIFY_NAMES)
        if handle in (None, _INVALID_HANDLE):
            raise ctypes.WinError(ctypes.get_last_error())
        self.handles = [handle]

    def look(self):
        if not _signaled(self.handles[0]):
            return None
        if not _kernel32.FindNextChangeNotification(self.handles[0]):
            raise ctypes.WinError(ctypes.get_last_error())
        return 0, KQ_NOTE_WRITE, 0

    def close(self):
        _kernel32.FindCloseChangeNotification(self.handles[0])


class _LockWatch:
    """NOTE_FUNLOCK on a directory: a lock on it was let go of, or its holder has gone.

    The lock is a named object (see flock), which goes with its last holder, however that ends. Windows announces that
    to nobody, and whoever opened the object to wait on it would keep it there. So its name is looked up, every
    _LOCK_LOOK milliseconds and only while somebody waits in control(). A look takes a few microseconds.
    """
    every, handles = _LOCK_LOOK, ()

    def __init__(self, descriptor):
        self.names = _lock_names(msvcrt.get_osfhandle(descriptor)) or ()
        self.held = [_marked(name) for name in self.names]

    def look(self):
        before, self.held = self.held, [_marked(name) for name in self.names]
        return (0, KQ_NOTE_FUNLOCK, 0) if any(was and now is False for was, now in zip(before, self.held)) else None

    def close(self):
        pass


class _DirectoryWatch:
    """EVFILT_VNODE on a directory: those of the two above that are asked for, as one event."""
    def __init__(self, descriptor, notes):
        self.parts = [watch(descriptor) for note, watch in ((KQ_NOTE_FUNLOCK, _LockWatch), (KQ_NOTE_WRITE, _ChangeWatch))
                      if notes & note]
        self.handles = [handle for part in self.parts for handle in part.handles]
        self.every = min(part.every for part in self.parts)

    def look(self):
        happened = [found for part in self.parts if (found := part.look())]
        return (0, sum(notes for _, notes, _ in happened), 0) if happened else None

    def close(self):
        for part in self.parts:
            part.close()


class _ProcessWatch:
    """EVFILT_PROC, NOTE_EXIT."""
    every = _INFINITE

    def __init__(self, identifier):
        self.handles = [_process(identifier)]
        if _signaled(self.handles[0]):
            self.close()
            raise ProcessLookupError(errno.ESRCH, "No such process")

    def look(self):
        return (0, KQ_NOTE_EXIT, 0) if _signaled(self.handles[0]) else None

    def close(self):
        _kernel32.CloseHandle(self.handles[0])


class _PipeWatch:
    """EVFILT_READ on a pipe: it holds something to read, or its last writer has gone.

    A wait on a pipe's handle says nothing. A read of no bytes ends when the pipe holds something or has no writer
    left, and takes nothing out, so a thread makes one, and all there is stays for os.read to find.

    Windows does one thing at a time with a pipe opened as a child's standard input is: while that read waits, any
    other call on the pipe waits too, PeekNamedPipe included. So look() touches the pipe only when no read is out.
    An os.read meanwhile waits behind it, which is right: there is nothing to read yet, and both end when there is.
    """
    every = _INFINITE

    def __init__(self, descriptor):
        self.pipe = msvcrt.get_osfhandle(descriptor)
        self.reader = None
        ended = _kernel32.CreateEventExW(None, None, _MANUAL_RESET, _EVENT_ALL_ACCESS)
        if not ended:
            raise ctypes.WinError(ctypes.get_last_error())
        self.handles = [ended]

    def _read_nothing(self):
        _kernel32.ReadFile(self.pipe, ctypes.create_string_buffer(1), 0, ctypes.byref(wintypes.DWORD()), None)
        _kernel32.SetEvent(self.handles[0])

    def look(self):
        if self.reader:
            if not _signaled(self.handles[0]):
                return None
            self.reader.join()
            self.reader = None
        available = wintypes.DWORD()
        if not _kernel32.PeekNamedPipe(self.pipe, None, 0, None, ctypes.byref(available), None):
            if (code := ctypes.get_last_error()) != 109:   # ERROR_BROKEN_PIPE: no writer is left
                raise ctypes.WinError(code)
            return KQ_EV_EOF, 0, 0
        if available.value:
            return 0, 0, available.value
        _kernel32.ResetEvent(self.handles[0])
        self.reader = threading.Thread(target=self._read_nothing, name="lad_agent_posix pipe watch", daemon=True)
        self.reader.start()
        return None

    def close(self):
        # A read that is still out ends with the pipe or the process, and signals the event then: it keeps it.
        if not self.reader:
            _kernel32.CloseHandle(self.handles[0])


class kqueue:
    def __init__(self):
        self._watches = {}   # (ident, filter) -> (watch, registered kevent)
        self.closed = False

    def close(self):
        self.closed = True
        while self._watches:
            self._remove(next(iter(self._watches)))

    __del__ = close

    def _remove(self, key):
        self._watches.pop(key)[0].close()

    def _change(self, event):
        key = (event.ident, event.filter)
        if event.flags & KQ_EV_DELETE:
            if key not in self._watches:
                raise FileNotFoundError(errno.ENOENT, "No such kevent")
            return self._remove(key)
        if not event.flags & KQ_EV_ADD:
            raise NotImplementedError(f"LAD's Windows runtime provides kevent flags ADD and DELETE only: {event!r}")
        mode = os.fstat(event.ident).st_mode if event.filter in (KQ_FILTER_READ, KQ_FILTER_VNODE) else 0
        if (event.filter == KQ_FILTER_VNODE and stat.S_ISDIR(mode)
                and event.fflags and not event.fflags & ~(KQ_NOTE_WRITE | KQ_NOTE_FUNLOCK)):
            watch = _DirectoryWatch(event.ident, event.fflags)
        elif event.filter == KQ_FILTER_PROC and event.fflags == KQ_NOTE_EXIT:
            watch = _ProcessWatch(event.ident)
        elif event.filter == KQ_FILTER_READ and stat.S_ISFIFO(mode):
            watch = _PipeWatch(event.ident)
        else:
            raise NotImplementedError("LAD's Windows runtime provides kqueue for a directory's NOTE_WRITE and NOTE_FUNLOCK, "
                                      f"a process's NOTE_EXIT and what a pipe holds only: {event!r}")
        if key in self._watches:
            self._remove(key)
        self._watches[key] = (watch, event)

    def _look(self, max_events):
        events = []
        for key, (watch, registered) in list(self._watches.items()):
            if len(events) == max_events:
                break
            if happened := watch.look():
                flags, notes, data = happened
                events.append(kevent(*key, registered.flags | flags, notes, data, registered.udata))
                if key[1] == KQ_FILTER_PROC or registered.flags & KQ_EV_ONESHOT:
                    # A process exits once.
                    self._remove(key)
        return events

    def control(self, changelist, max_events, timeout=None):
        if self.closed:
            raise ValueError("I/O operation on closed kqueue object")
        for event in changelist or ():
            self._change(event)
        if not max_events:
            return []
        if timeout is None and not self._watches:
            raise NotImplementedError("LAD's Windows runtime cannot wait without end on a kqueue that watches nothing.")
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            events = self._look(max_events)
            left = _INFINITE if deadline is None else max(0, int((deadline - time.monotonic()) * 1000 + 0.999))
            if events or not left:
                return events
            watches = [watch for watch, _ in self._watches.values()]
            handles = [handle for watch in watches for handle in watch.handles]
            wait = min([left] + [watch.every for watch in watches])
            if not handles:
                time.sleep(wait / 1000)
            elif _kernel32.WaitForMultipleObjects(len(handles), (wintypes.HANDLE * len(handles))(*handles), False,
                                                  wait) == _WAIT_FAILED:
                raise ctypes.WinError(ctypes.get_last_error())
