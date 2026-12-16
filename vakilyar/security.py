from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from urllib.parse import urlsplit


class ProtectionError(RuntimeError):
    pass


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_byte))]


class WindowsProtector:
    """DPAPI binds local case data to the current Windows user; no key file."""

    def __init__(self):
        if os.name != "nt":
            raise ProtectionError("این نسخه برای ویندوز و حفاظت محلی DPAPI آماده شده است.")
        self.crypt = ctypes.WinDLL("crypt32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        blobptr = ctypes.POINTER(_Blob)
        self.crypt.CryptProtectData.argtypes = [
            blobptr, wintypes.LPCWSTR, blobptr, ctypes.c_void_p,
            ctypes.c_void_p, wintypes.DWORD, blobptr,
        ]
        self.crypt.CryptUnprotectData.argtypes = [
            blobptr, ctypes.c_void_p, blobptr, ctypes.c_void_p,
            ctypes.c_void_p, wintypes.DWORD, blobptr,
        ]
        self.crypt.CryptProtectData.restype = wintypes.BOOL
        self.crypt.CryptUnprotectData.restype = wintypes.BOOL
        self.kernel.LocalFree.argtypes = [ctypes.c_void_p]
        self.kernel.LocalFree.restype = ctypes.c_void_p

    def _convert(self, data: bytes, decrypt: bool) -> bytes:
        buffer = ctypes.create_string_buffer(data)
        source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
        result = _Blob()
        if decrypt:
            ok = self.crypt.CryptUnprotectData(
                ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)
            )
        else:
            ok = self.crypt.CryptProtectData(
                ctypes.byref(source), "Vakilyar local records", None, None,
                None, 1, ctypes.byref(result),
            )
        if not ok:
            raise ProtectionError("حفاظت یا خواندن دادهٔ محلی ناموفق بود؛ با همان حساب ویندوز اجرا کنید.")
        try:
            return ctypes.string_at(result.data, result.size)
        finally:
            self.kernel.LocalFree(result.data)

    def encrypt(self, data: bytes) -> bytes:
        return self._convert(data, False)

    def decrypt(self, data: bytes) -> bytes:
        return self._convert(data, True)


def official_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        return (
            parts.scheme == "https"
            and (host == "adliran.ir" or host.endswith(".adliran.ir"))
            and parts.port in (None, 443)
            and not parts.username and not parts.password
        )
    except ValueError:
        return False


def safe_source(url: str) -> str:
    """Do not persist query strings, fragments or potentially personal paths."""
    return f"https://{urlsplit(url).hostname}/" if official_url(url) else ""
