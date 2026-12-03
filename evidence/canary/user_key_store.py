"""Read a user's existing DPAPI CurrentUser blob through the Windows state boundary."""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import os

import windows_boundary as boundary


LIMIT = 8192
ENTROPY = b"llmall-next40-USER-HMAC-v1"


class KeyError(ValueError):
    """Fixed key-store refusal without paths, keys or Windows payloads."""


class _Blob(c.Structure):
    _fields_ = [("size", w.DWORD), ("data", c.POINTER(c.c_ubyte))]


def _blob(buffer):
    return _Blob(len(buffer), c.cast(buffer, c.POINTER(c.c_ubyte)))


def _unprotect(ciphertext):
    body = c.create_string_buffer(ciphertext, len(ciphertext))
    context = c.create_string_buffer(ENTROPY, len(ENTROPY))
    source, entropy, result = _blob(body), _blob(context), _Blob()
    unprotect = boundary._api("crypt32", "CryptUnprotectData", w.BOOL,
                              c.POINTER(_Blob), w.LPVOID, c.POINTER(_Blob), w.LPVOID,
                              w.LPVOID, w.DWORD, c.POINTER(_Blob))
    if not unprotect(c.byref(source), None, c.byref(entropy), None, None, 1, c.byref(result)):
        raise KeyError("USER_KEY_UNAVAILABLE")  # CRYPTPROTECT_UI_FORBIDDEN
    try:
        if not result.data or not 32 <= result.size <= 1024:
            raise KeyError("USER_KEY_UNAVAILABLE")
        key = bytearray(result.size)
        destination = (c.c_ubyte * result.size).from_buffer(key)
        c.memmove(destination, result.data, result.size)
        return key
    finally:
        if result.data:
            c.memset(result.data, 0, result.size)
            boundary._free(result.data)


@contextmanager
def read_user_key(state_root, expected_sid):
    """Yield a short-lived mutable key. The root and SID come from verified preflight state."""
    try:
        if boundary.current_user_sid() != expected_sid:
            raise KeyError("USER_ACCOUNT_MISMATCH")
        with boundary.private_state_file(state_root / "user-key.dpapi") as (fd, _):
            size = os.fstat(fd).st_size
            if not 0 < size <= LIMIT:
                raise KeyError("USER_KEY_UNAVAILABLE")
            encrypted = os.read(fd, size + 1)
            if len(encrypted) != size:
                raise KeyError("USER_KEY_UNAVAILABLE")
        key = _unprotect(encrypted)
    except (boundary.BoundaryError, OSError):
        raise KeyError("USER_KEY_UNAVAILABLE") from None
    try:
        yield key
    finally:
        key[:] = b"\0" * len(key)
