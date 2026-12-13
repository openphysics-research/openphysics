"""Owner-only file creation for local secret-bearing files."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def open_owner_only_file(path: str | Path) -> int:
    """Create ``path`` exclusively and return a write-only file descriptor.

    On POSIX this is an ``O_EXCL`` 0600 create. On Windows it is a native
    ``CreateFileW`` call whose protected DACL grants full control only to the
    current user. The restriction therefore exists before the first secret byte
    is written on either platform.
    """
    target = Path(path)
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows CI
        return _open_owner_only_file_windows(target)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except Exception:
        os.close(fd)
        target.unlink(missing_ok=True)
        raise
    return fd


def enforce_owner_only_file(path: str | Path) -> None:
    """Re-assert the owner-only protection on an existing file."""
    target = Path(path)
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows CI
        _enforce_owner_only_file_windows(target)
    else:
        os.chmod(target, 0o600)


def _windows_security_descriptor():  # pragma: no cover - Windows-only helper
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", wintypes.LPVOID), ("Attributes", wintypes.DWORD)]

    class TOKEN_USER(ctypes.Structure):
        _fields_ = [("User", SID_AND_ATTRIBUTES)]

    advapi32.OpenProcessToken.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    )
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = (
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.LPWSTR),
    )
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.DWORD),
    )
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = (wintypes.HLOCAL,)
    kernel32.LocalFree.restype = wintypes.HLOCAL

    token = wintypes.HANDLE()
    token_query = 0x0008
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), token_query, ctypes.byref(token)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        required = wintypes.DWORD()
        token_user_class = 1
        advapi32.GetTokenInformation(
            token, token_user_class, None, 0, ctypes.byref(required)
        )
        error_insufficient_buffer = 122
        if ctypes.get_last_error() != error_insufficient_buffer or required.value == 0:
            raise ctypes.WinError(ctypes.get_last_error())
        buffer = ctypes.create_string_buffer(required.value)
        if not advapi32.GetTokenInformation(
            token,
            token_user_class,
            buffer,
            required.value,
            ctypes.byref(required),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        token_user = ctypes.cast(buffer, ctypes.POINTER(TOKEN_USER)).contents
        sid_string = wintypes.LPWSTR()
        if not advapi32.ConvertSidToStringSidW(
            token_user.User.Sid, ctypes.byref(sid_string)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            # Protected DACL, one ACE: the current user has full access. No
            # inherited broad Users/Everyone ACE can make the bearer token public.
            sddl = f"D:P(A;;FA;;;{sid_string.value})"
        finally:
            kernel32.LocalFree(ctypes.cast(sid_string, wintypes.LPVOID))
    finally:
        kernel32.CloseHandle(token)

    descriptor = wintypes.LPVOID()
    sddl_revision_1 = 1
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, sddl_revision_1, ctypes.byref(descriptor), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return descriptor, advapi32, kernel32


def _open_owner_only_file_windows(path: Path) -> int:  # pragma: no cover - Windows only
    import ctypes
    import msvcrt
    from ctypes import wintypes

    descriptor, _advapi32, kernel32 = _windows_security_descriptor()

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", wintypes.LPVOID),
            ("bInheritHandle", wintypes.BOOL),
        ]

    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(SECURITY_ATTRIBUTES),
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    attributes = SECURITY_ATTRIBUTES(
        ctypes.sizeof(SECURITY_ATTRIBUTES), descriptor, False
    )
    generic_write = 0x40000000
    create_new = 1
    file_attribute_normal = 0x00000080
    try:
        handle = kernel32.CreateFileW(
            str(path),
            generic_write,
            0,
            ctypes.byref(attributes),
            create_new,
            file_attribute_normal,
            None,
        )
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            # open_osfhandle transfers ownership of the Win32 handle to the fd.
            return msvcrt.open_osfhandle(handle, os.O_WRONLY)
        except Exception:
            kernel32.CloseHandle(handle)
            raise
    finally:
        kernel32.LocalFree(descriptor)


def _enforce_owner_only_file_windows(path: Path) -> None:  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes

    descriptor, advapi32, kernel32 = _windows_security_descriptor()
    advapi32.SetFileSecurityW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.LPVOID,
    )
    advapi32.SetFileSecurityW.restype = wintypes.BOOL
    dacl_security_information = 0x00000004
    protected_dacl_security_information = 0x80000000
    try:
        if not advapi32.SetFileSecurityW(
            str(path),
            dacl_security_information | protected_dacl_security_information,
            descriptor,
        ):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.LocalFree(descriptor)
