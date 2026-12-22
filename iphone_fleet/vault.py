"""Keeps passwords and API keys unreadable on disk.

On Windows they are encrypted for this Windows account (DPAPI), so a copied file is useless elsewhere.
ponytail: on macOS and Linux they are plain text in a file only the owner may read; use the keychain if that matters.
"""

import base64
import ctypes
import sys

MARK = "dpapi:"


class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(function, data):
    given, result = _Blob(len(data), ctypes.create_string_buffer(data, len(data))), _Blob()
    no_window = 1
    if not getattr(ctypes.windll.crypt32, function)(
        ctypes.byref(given), None, None, None, None, no_window, ctypes.byref(result)
    ):
        raise OSError("Windows could not decrypt a saved password. Was it saved by another Windows account?")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(result.data)


def seal(text):
    if sys.platform != "win32" or not text or text.startswith((MARK, "env:")):
        return text
    return MARK + base64.b64encode(_dpapi("CryptProtectData", text.encode())).decode()


def unseal(text):
    if not text.startswith(MARK):
        return text
    return _dpapi("CryptUnprotectData", base64.b64decode(text[len(MARK) :])).decode()
