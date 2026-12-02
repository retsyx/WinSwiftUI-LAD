"""What LAD's agent server (Engine/agent_server.py) uses of macOS that Windows Python lacks.

The agent server reaches the task workspace only through directory
descriptors, so that a symbolic link planted in the workspace is never
followed, and it waits for the app's answers with kqueue. Windows Python has
neither: os.open cannot open a directory, refuses dir_fd, and has no
O_DIRECTORY or O_NOFOLLOW; select has no kqueue.

Windows itself has all of it, so this is the real behaviour and not an
approximation:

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
  * Only the two kqueue filters above exist. Anything else raises
    NotImplementedError naming what was asked for.

sitecustomize makes these reachable: it shows the names to agent_server.py
alone, and passes os.open, os.replace and os.unlink here only when they are
given a directory descriptor or one of the two flags.
"""
import ctypes
from ctypes import wintypes
import errno
import msvcrt
import os
import struct
import sys
import time

O_DIRECTORY = 0x01000000
O_NOFOLLOW = 0x02000000
O_CLOEXEC = os.O_NOINHERIT
O_NONBLOCK = 0

KQ_FILTER_VNODE, KQ_FILTER_PROC = -4, -5
KQ_EV_ADD, KQ_EV_DELETE, KQ_EV_ONESHOT, KQ_EV_CLEAR = 0x1, 0x2, 0x10, 0x20
KQ_NOTE_WRITE, KQ_NOTE_EXIT = 0x2, 0x80000000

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
_WAIT_TIMEOUT, _WAIT_FAILED, _INFINITE = 0x102, 0xFFFFFFFF, 0xFFFFFFFF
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


_ntdll = ctypes.WinDLL("ntdll")
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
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
_kernel32.WaitForMultipleObjects.restype = wintypes.DWORD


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


class kevent:
    def __init__(self, ident, filter=-1, flags=KQ_EV_ADD, fflags=0, data=0, udata=0):
        self.ident = ident if isinstance(ident, int) else ident.fileno()
        self.filter, self.flags, self.fflags, self.data, self.udata = filter, flags, fflags, data, udata

    def __repr__(self):
        return f"<lad_agent_posix.kevent ident={self.ident} filter={self.filter} flags={self.flags:#x} fflags={self.fflags:#x}>"


class kqueue:
    def __init__(self):
        self._watches = {}   # (ident, filter) -> (wait handle, registered kevent)
        self.closed = False

    def close(self):
        self.closed = True
        while self._watches:
            self._remove(next(iter(self._watches)))

    __del__ = close

    def _remove(self, key):
        handle, _ = self._watches.pop(key)
        (_kernel32.FindCloseChangeNotification if key[1] == KQ_FILTER_VNODE else _kernel32.CloseHandle)(handle)

    def _change(self, event):
        key = (event.ident, event.filter)
        if event.flags & KQ_EV_DELETE:
            if key not in self._watches:
                raise FileNotFoundError(errno.ENOENT, "No such kevent")
            return self._remove(key)
        if not event.flags & KQ_EV_ADD:
            raise NotImplementedError(f"LAD's Windows runtime provides kevent flags ADD and DELETE only: {event!r}")
        if event.filter == KQ_FILTER_VNODE and event.fflags == KQ_NOTE_WRITE:
            path = ctypes.create_unicode_buffer(32_768)
            if not _kernel32.GetFinalPathNameByHandleW(msvcrt.get_osfhandle(event.ident), path, len(path), 0):
                raise ctypes.WinError(ctypes.get_last_error())
            handle = _kernel32.FindFirstChangeNotificationW(path.value, False, _NOTIFY_NAMES)
            if handle in (None, _INVALID_HANDLE):
                raise ctypes.WinError(ctypes.get_last_error())
        elif event.filter == KQ_FILTER_PROC and event.fflags == KQ_NOTE_EXIT:
            handle = _process(event.ident)
            if _kernel32.WaitForMultipleObjects(1, (wintypes.HANDLE * 1)(handle), False, 0) == 0:
                _kernel32.CloseHandle(handle)
                raise ProcessLookupError(errno.ESRCH, "No such process")
        else:
            raise NotImplementedError("LAD's Windows runtime provides kqueue for a directory's NOTE_WRITE "
                                      f"and a process's NOTE_EXIT only: {event!r}")
        if key in self._watches:
            self._remove(key)
        self._watches[key] = (handle, event)

    def control(self, changelist, max_events, timeout=None):
        if self.closed:
            raise ValueError("I/O operation on closed kqueue object")
        for event in changelist or ():
            self._change(event)
        events = []
        milliseconds = _INFINITE if timeout is None else min(max(0, int(timeout * 1000 + 0.999)), 0xFFFFFFFE)
        if max_events and not self._watches:
            if timeout is None:
                raise NotImplementedError("LAD's Windows runtime cannot wait without end on a kqueue that watches nothing.")
            time.sleep(max(0, timeout))
        while len(events) < max_events and self._watches:
            keys = list(self._watches)
            handles = (wintypes.HANDLE * len(keys))(*(self._watches[key][0] for key in keys))
            index = _kernel32.WaitForMultipleObjects(len(keys), handles, False, 0 if events else milliseconds)
            if index == _WAIT_TIMEOUT:
                break
            if index == _WAIT_FAILED or index >= len(keys):
                raise ctypes.WinError(ctypes.get_last_error())
            key = keys[index]
            handle, registered = self._watches[key]
            events.append(kevent(key[0], key[1], registered.flags, registered.fflags))
            if key[1] == KQ_FILTER_PROC or registered.flags & KQ_EV_ONESHOT:
                # A process exits once.
                self._remove(key)
            elif not _kernel32.FindNextChangeNotification(handle):
                raise ctypes.WinError(ctypes.get_last_error())
        return events
