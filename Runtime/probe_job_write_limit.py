"""What a job object can and cannot do about the size of files its process writes.

LAD's worker bounds file size with setrlimit(RLIMIT_FSIZE), which Windows does
not have (see shims/resource.py). The sandbox of work package 2.5 puts the
worker in a job object. This file measures what that job can enforce from
outside the process, where an agent-written program cannot reach it. It is a
measurement for that package's design, not part of the payload.

A job has no limit on file size. It does have a limit on the bytes its
processes write (JOBOBJECT_NOTIFICATION_LIMIT_INFORMATION.IoWriteBytesLimit),
which stops nothing by itself: it posts a message to the job's completion
port, and whoever holds the job may then end it. Three children are run under
an 8 MB limit:

  writes     writes 32 MB to a file, 1 MB at a time
  truncates  makes a 64 MB file with Python's truncate (the C runtime extends
             a file by writing zeros, so this is 64 MB of writes too)
  seeks      seeks to 64 MB and writes one byte

Usage: python -I -B probe_job_write_limit.py   (any Python 3 on Windows)
"""
import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
import tempfile
import time

LIMIT = 8 * 1024 * 1024
CHILDREN = {
    "writes": "with open(path, 'wb', buffering=0) as stream:\n    for _ in range(32): stream.write(bytes(1 << 20))",
    "truncates": "with open(path, 'wb') as stream: stream.truncate(64 << 20)",
    "seeks": "with open(path, 'wb') as stream: stream.seek((64 << 20) - 1); stream.write(b'0')",
}


class NotificationLimits(ctypes.Structure):
    _fields_ = [("IoReadBytesLimit", ctypes.c_uint64), ("IoWriteBytesLimit", ctypes.c_uint64),
                ("PerJobUserTimeLimit", ctypes.c_int64), ("JobMemoryLimit", ctypes.c_uint64),
                ("RateControlTolerance", ctypes.c_int), ("RateControlToleranceInterval", ctypes.c_int),
                ("LimitFlags", wintypes.DWORD)]


class CompletionPort(ctypes.Structure):
    _fields_ = [("CompletionKey", ctypes.c_void_p), ("CompletionPort", wintypes.HANDLE)]


class Accounting(ctypes.Structure):   # JOBOBJECT_BASIC_AND_IO_ACCOUNTING_INFORMATION
    _fields_ = [("Times", ctypes.c_int64 * 4), ("Counts", wintypes.DWORD * 4), ("Operations", ctypes.c_uint64 * 3),
                ("ReadTransferCount", ctypes.c_uint64), ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64)]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateJobObjectW.restype = kernel32.CreateIoCompletionPort.restype = wintypes.HANDLE
kernel32.CreateIoCompletionPort.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
kernel32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.GetQueuedCompletionStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD),
                                               ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p), wintypes.DWORD]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def must(result):
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())
    return result


def run(name, body, folder):
    path = os.path.join(folder, name + ".bin")
    job = must(kernel32.CreateJobObjectW(None, None))
    port = must(kernel32.CreateIoCompletionPort(wintypes.HANDLE(-1), None, None, 1))
    association = CompletionPort(1, port)
    must(kernel32.SetInformationJobObject(job, 7, ctypes.byref(association), ctypes.sizeof(association)))
    limits = NotificationLimits(IoWriteBytesLimit=LIMIT, LimitFlags=0x00020000)   # JOB_OBJECT_LIMIT_JOB_WRITE_BYTES
    must(kernel32.SetInformationJobObject(job, 12, ctypes.byref(limits), ctypes.sizeof(limits)))
    # The child waits for a line, so that it is in the job before it writes,
    # and says when it has finished with its file.
    code = f"import sys, time\npath = sys.argv[1]\nsys.stdin.readline()\n{body}\nprint('done', flush=True)\ntime.sleep(60)"
    child = subprocess.Popen([sys.executable, "-I", "-c", code, path], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    must(kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(int(child._handle))))
    child.stdin.write(b"\n")
    child.stdin.flush()
    child.stdout.readline()
    started = time.monotonic()
    message, key, value = wintypes.DWORD(), ctypes.c_void_p(), ctypes.c_void_p()
    notified, deadline = None, time.monotonic() + 15
    while time.monotonic() < deadline and notified is None:
        if kernel32.GetQueuedCompletionStatus(port, ctypes.byref(message), ctypes.byref(key), ctypes.byref(value), 100):
            if message.value == 11:   # JOB_OBJECT_MSG_NOTIFICATION_LIMIT
                notified = time.monotonic() - started
    accounting = Accounting()
    must(kernel32.QueryInformationJobObject(job, 8, ctypes.byref(accounting), ctypes.sizeof(accounting), None))
    kernel32.TerminateJobObject(job, 1)
    child.wait()
    kernel32.CloseHandle(job)
    kernel32.CloseHandle(port)
    print(f"{name:10} file {os.path.getsize(path) / (1 << 20):3.0f} MB, job counted {accounting.WriteTransferCount:>10,} bytes written, "
          + ("job was NOT notified in 15 s" if notified is None else f"job notified {notified:.1f} s after the file was complete"))


if __name__ == "__main__":
    print(f"limit on bytes written by the job: {LIMIT >> 20} MB")
    with tempfile.TemporaryDirectory() as folder:
        for name, body in CHILDREN.items():
            run(name, body, folder)
