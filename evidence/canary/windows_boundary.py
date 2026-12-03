"""Windows Native trust and replay filesystem boundaries for the canary."""

from contextlib import ExitStack, contextmanager
import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re


_TRUST_ROOT = Path(r"C:\Program Files\llmall-canary")
_SYSTEM = "S-1-5-18"
_OWNER_RIGHTS = "S-1-3-4"
_TRUST_WRITERS = frozenset({
    _SYSTEM,
    "S-1-5-32-544",  # BUILTIN\Administrators
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",  # TrustedInstaller
})
_PINS = "approval-authority-pins.json"
_POLICY = "provider-policy.json"
_BAD_HANDLE = c.c_void_p(-1).value
_READ_CONTROL = 0x20000
_READ_ATTRIBUTES = 0x80
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_METADATA_READ = _READ_CONTROL | _READ_ATTRIBUTES
_SHARE_READ = 1
_SHARE_ALL = 7
_DIRECTORY = 0x10
_REPARSE_POINT = 0x400
_INHERIT_ONLY_ACE = 0x08
_DELETE_CHILD, _DELETE, _WRITE_DAC, _WRITE_OWNER = 0x40, 0x10000, 0x40000, 0x80000
_ANCESTOR_RISK = _DELETE_CHILD | _WRITE_DAC | _WRITE_OWNER
WINDOWS_TRUST_DIRECTORY_MASKS = (0x2, 0x4, 0x10, _DELETE_CHILD, 0x100, _DELETE, _WRITE_DAC, _WRITE_OWNER)
WINDOWS_TRUST_FILE_MASKS = tuple(mask for mask in WINDOWS_TRUST_DIRECTORY_MASKS if mask != _DELETE_CHILD)
WINDOWS_OPEN_EXISTING = 3
WINDOWS_TRUST_OPEN_FLAGS = 0x02000000 | 0x00200000  # BACKUP_SEMANTICS | OPEN_REPARSE_POINT


class BoundaryError(ValueError):
    """Safe result code, with the underlying Windows status when available."""

    def __init__(self, code, winerror=None):
        super().__init__(code)
        self.code = code
        self.winerror = winerror


@dataclass(frozen=True)
class FileIdentity:
    volume_serial: int
    file_id: bytes


class _FileIdInfo(c.Structure):
    _fields_ = [("volume_serial", c.c_ulonglong), ("file_id", c.c_ubyte * 16)]


class _AttributeTagInfo(c.Structure):
    _fields_ = [("attributes", w.DWORD), ("tag", w.DWORD)]


class _StandardInfo(c.Structure):
    _fields_ = [("allocation_size", c.c_longlong), ("end_of_file", c.c_longlong),
                ("number_of_links", w.DWORD), ("delete_pending", w.BYTE), ("directory", w.BYTE)]


class _AclSizeInfo(c.Structure):
    _fields_ = [("ace_count", w.DWORD), ("bytes_used", w.DWORD), ("bytes_free", w.DWORD)]


class _AceHeader(c.Structure):
    _fields_ = [("type", w.BYTE), ("flags", w.BYTE), ("size", w.WORD)]


class _SidAndAttributes(c.Structure):
    _fields_ = [("sid", w.LPVOID), ("attributes", w.DWORD)]


@lru_cache
def _api(dll, name, result, *args):
    fn = getattr(c.WinDLL(dll, use_last_error=True, winmode=0x800), name)
    fn.restype = result
    fn.argtypes = args
    return fn


def _require_windows():
    if os.name != "nt":
        raise BoundaryError("WINDOWS_NATIVE_REQUIRED")


def _close(handle):
    _api("kernel32", "CloseHandle", w.BOOL, w.HANDLE)(handle)


def _free(pointer):
    _api("kernel32", "LocalFree", w.LPVOID, w.LPVOID)(pointer)


def _check(ok, code):
    if not ok:
        raise BoundaryError(code, c.get_last_error())


def _sid_string(sid, code):
    string = w.LPWSTR()
    native = _api("advapi32", "ConvertSidToStringSidW", w.BOOL, w.LPVOID, c.POINTER(w.LPWSTR))
    _check(native(sid, c.byref(string)), code)
    try:
        return string.value
    finally:
        _free(string)


def current_user_sid():
    _require_windows()
    process = _api("kernel32", "GetCurrentProcess", w.HANDLE)()
    open_token = _api("advapi32", "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, c.POINTER(w.HANDLE))
    token_info = _api("advapi32", "GetTokenInformation", w.BOOL, w.HANDLE, w.DWORD,
                      w.LPVOID, w.DWORD, c.POINTER(w.DWORD))
    token, needed = w.HANDLE(), w.DWORD()
    code = "WINDOWS_PROCESS_IDENTITY_UNAVAILABLE"
    _check(open_token(process, 8, c.byref(token)), code)  # TOKEN_QUERY
    try:
        token_info(token, 1, None, 0, c.byref(needed))  # TokenUser
        if not needed.value:
            raise BoundaryError(code, c.get_last_error())
        payload = c.create_string_buffer(needed.value)
        _check(token_info(token, 1, payload, needed.value, c.byref(needed)), code)
        return _sid_string(_SidAndAttributes.from_buffer(payload).sid, code)
    finally:
        _close(token)


def _local_path(path, purpose):
    _require_windows()
    path = Path(path)
    if (not path.is_absolute() or not re.fullmatch(r"[A-Za-z]:", path.drive)
            or any(part == ".." or part.endswith((" ", ".")) or ":" in part for part in path.parts[1:])):
        raise BoundaryError(f"{purpose}_PATH_UNSAFE")
    if _api("kernel32", "GetDriveTypeW", w.UINT, w.LPCWSTR)(path.anchor) != 3:  # DRIVE_FIXED
        raise BoundaryError(f"{purpose}_VOLUME_UNSUPPORTED")
    fs = c.create_unicode_buffer(32)
    flags = w.DWORD()
    native = _api("kernel32", "GetVolumeInformationW", w.BOOL, w.LPCWSTR, w.LPWSTR, w.DWORD,
                  c.POINTER(w.DWORD), c.POINTER(w.DWORD), c.POINTER(w.DWORD), w.LPWSTR, w.DWORD)
    code = f"{purpose}_VOLUME_UNSUPPORTED"
    _check(native(path.anchor, None, 0, None, None, c.byref(flags), fs, len(fs)), code)
    if fs.value != "NTFS" or not flags.value & 8:  # FILE_PERSISTENT_ACLS
        raise BoundaryError(code)
    return path


@contextmanager
def _open_windows(path, access, share, code):
    open_file = _api("kernel32", "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD,
                     w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    handle = open_file(str(path), access, share, None, WINDOWS_OPEN_EXISTING, WINDOWS_TRUST_OPEN_FLAGS, None)
    _check(handle != _BAD_HANDLE, code)
    try:
        yield handle
    finally:
        _close(handle)


def _file_info(handle, kind, info, code):
    get_info = _api("kernel32", "GetFileInformationByHandleEx", w.BOOL,
                    w.HANDLE, c.c_int, w.LPVOID, w.DWORD)
    _check(get_info(handle, kind, c.byref(info), c.sizeof(info)), code)
    return info


def _identity(handle, directory, purpose):
    code = f"{purpose}_FILE_IDENTITY_UNSAFE"
    attributes = _file_info(handle, 9, _AttributeTagInfo(), code).attributes
    if attributes & _REPARSE_POINT:
        raise BoundaryError(f"{purpose}_REPARSE_POINT")
    if bool(attributes & _DIRECTORY) != directory:
        raise BoundaryError(f"{purpose}_TYPE_UNSAFE")
    standard = _file_info(handle, 1, _StandardInfo(), code)
    if standard.delete_pending or (not directory and standard.number_of_links != 1):
        raise BoundaryError(code)
    native = _file_info(handle, 18, _FileIdInfo(), code)  # FileIdInfo
    file_id = bytes(native.file_id)
    if not any(file_id):
        raise BoundaryError(code)
    return FileIdentity(native.volume_serial, file_id)


@contextmanager
def _descriptor(handle, purpose):
    pointer = c.POINTER(w.LPVOID)
    get_security = _api("advapi32", "GetSecurityInfo", w.DWORD, w.HANDLE, c.c_int, w.DWORD,
                        pointer, pointer, pointer, pointer, pointer)
    owner, acl, descriptor = w.LPVOID(), w.LPVOID(), w.LPVOID()
    status = get_security(handle, 1, 5, c.byref(owner), None, c.byref(acl), None, c.byref(descriptor))
    if status:
        raise BoundaryError(f"{purpose}_ACL_UNREADABLE", status)
    try:
        if not owner.value or not acl.value:
            raise BoundaryError(f"{purpose}_ACL_UNSAFE")
        yield _sid_string(owner, f"{purpose}_ACL_UNREADABLE"), acl
    finally:
        _free(descriptor)


def _check_dacl(acl, owner, writers, forbidden, inherited, purpose):
    info = _AclSizeInfo()
    get_acl_info = _api("advapi32", "GetAclInformation", w.BOOL,
                        w.LPVOID, w.LPVOID, w.DWORD, c.c_int)
    valid_acl = _api("advapi32", "IsValidAcl", w.BOOL, w.LPVOID)
    get_ace = _api("advapi32", "GetAce", w.BOOL, w.LPVOID, w.DWORD, c.POINTER(w.LPVOID))
    code = f"{purpose}_ACL_UNSAFE"
    _check(valid_acl(acl) and get_acl_info(acl, c.byref(info), c.sizeof(info), 2), code)
    for index in range(info.ace_count):
        pointer = w.LPVOID()
        _check(get_ace(acl, index, c.byref(pointer)), code)
        header = _AceHeader.from_address(pointer.value)
        if not inherited and header.flags & _INHERIT_ONLY_ACE:
            continue
        if header.type not in (0, 1) or header.size < 16:
            raise BoundaryError(code)  # Reject ACL forms whose access we do not model.
        if header.type == 1:  # ACCESS_DENIED_ACE cannot grant any of the forbidden rights.
            continue
        mask = w.DWORD.from_address(pointer.value + 4).value
        if mask & _GENERIC_WRITE:
            mask |= 0x120116  # FILE_GENERIC_WRITE
        if mask & 0x10000000:
            mask |= 0x1F01FF  # FILE_ALL_ACCESS
        if mask & forbidden:
            trustee = _sid_string(pointer.value + 8, code)
            if trustee == _OWNER_RIGHTS:
                trustee = owner
            if trustee not in writers:
                raise BoundaryError(code)


def trust_metadata(handle, *, directory, owners, writers, forbidden, inherited, purpose):
    """Inspect type, identity, owner and DACL on an already opened handle."""
    identity = _identity(handle, directory, purpose)
    with _descriptor(handle, purpose) as (owner, acl):
        if owner not in owners:
            raise BoundaryError(f"{purpose}_OWNER_UNSAFE")
        _check_dacl(acl, owner, writers, forbidden, inherited, purpose)
    return identity


def _check_names(entries, purpose):
    # Metadata-only name lookups can coexist with an exclusive data handle.
    code = f"{purpose}_PATH_IDENTITY_CHANGED"
    for path, directory, expected in entries:
        with _open_windows(path, _READ_ATTRIBUTES, _SHARE_ALL, code) as handle:
            if _identity(handle, directory, purpose) != expected:
                raise BoundaryError(code)


@contextmanager
def _held_directories(path, *, purpose, trust_parent_only=False):
    path = _local_path(path, purpose)
    state = purpose == "STATE"
    user = current_user_sid() if state else None
    ancestor_writers = _TRUST_WRITERS | ({user} if state else set())
    entries = []
    with ExitStack() as stack:
        for component in (*reversed(path.parents), path):
            leaf = component == path
            trust_container = not state and (trust_parent_only or component == path.parent)
            if state and leaf:
                owners, writers, forbidden = {user}, {_SYSTEM, user}, 0xFFFFFFFF
            elif leaf or trust_container and component != Path(path.anchor):
                owners = writers = ancestor_writers
                forbidden = sum(WINDOWS_TRUST_DIRECTORY_MASKS)
            else:
                owners = writers = ancestor_writers
                forbidden = _ANCESTOR_RISK
            which = "ROOT" if leaf and not trust_parent_only else "PARENT"
            code = f"{purpose}_{which}_MISSING_OR_UNREADABLE"
            # FILE_LIST_DIRECTORY participates in sharing. Keep every handle until use ends.
            handle = stack.enter_context(_open_windows(component, _METADATA_READ | 1, _SHARE_READ, code))
            identity = trust_metadata(handle, directory=True, owners=owners, writers=writers,
                                      forbidden=forbidden, inherited=leaf and not trust_parent_only,
                                      purpose=purpose)
            if entries and identity.volume_serial != entries[0][2].volume_serial:
                raise BoundaryError(f"{purpose}_VOLUME_UNSUPPORTED")
            entries.append((component, True, identity))
        _check_names(entries, purpose)
        yield entries
        _check_names(entries, purpose)


@contextmanager
def private_state_directory(path):
    """Hold a pre-existing, enrolled private directory and its ancestors."""
    with _held_directories(path, purpose="STATE") as entries:
        yield entries[-1][2]


@contextmanager
def private_state_file(path, *, writable=False):
    """Provide an existing, private file descriptor and identity until the guard exits."""
    path = _local_path(path, "STATE")
    import msvcrt

    user = current_user_sid()
    data_access = _GENERIC_READ | (_GENERIC_WRITE if writable else 0)
    share = 0 if writable else _SHARE_READ
    with _held_directories(path.parent, purpose="STATE") as entries:
        with _open_windows(path, data_access, share, "STATE_FILE_MISSING_OR_UNREADABLE") as handle:
            identity = trust_metadata(handle, directory=False, owners={user}, writers={_SYSTEM, user},
                                      forbidden=0xFFFFFFFF, inherited=True, purpose="STATE")
            if identity.volume_serial != entries[-1][2].volume_serial:
                raise BoundaryError("STATE_VOLUME_UNSUPPORTED")
            checked = [*entries, (path, False, identity)]
            _check_names(checked, "STATE")
            # Duplicate the already verified handle for the CRT. No named data reopen is used.
            process = _api("kernel32", "GetCurrentProcess", w.HANDLE)()
            duplicate = _api("kernel32", "DuplicateHandle", w.BOOL, w.HANDLE, w.HANDLE,
                             w.HANDLE, c.POINTER(w.HANDLE), w.DWORD, w.BOOL, w.DWORD)
            copy = w.HANDLE()
            _check(duplicate(process, handle, process, c.byref(copy), 0, False, 2), "STATE_FILE_UNREADABLE")
            try:
                fd = msvcrt.open_osfhandle(copy.value, os.O_BINARY | (os.O_RDWR if writable else os.O_RDONLY))
            except OSError:
                _close(copy)
                raise BoundaryError("STATE_FILE_UNREADABLE") from None
            try:
                yield fd, identity
                _check_names(checked, "STATE")
            finally:
                os.close(fd)


def _require_trust_process():
    _require_windows()
    admin = _api("shell32", "IsUserAnAdmin", w.BOOL)
    if admin() or current_user_sid() == _SYSTEM:
        raise BoundaryError("TRUST_REQUIRES_UNELEVATED_USER")


def windows_trust_root():
    """Return the configured literal path without consulting caller state or environment."""
    _require_windows()
    return _TRUST_ROOT


def verify_trust_parent():
    """Verify the fixed directory's existing parents without opening trust material."""
    _require_trust_process()
    with _held_directories(windows_trust_root().parent, purpose="TRUST", trust_parent_only=True):
        pass


@contextmanager
def _trusted_file(entries, name, *, read_data):
    path = entries[-1][0] / name
    access = _GENERIC_READ if read_data else _METADATA_READ
    with _open_windows(path, access, _SHARE_READ, "TRUST_FILE_MISSING_OR_UNREADABLE") as handle:
        identity = trust_metadata(handle, directory=False, owners=_TRUST_WRITERS, writers=_TRUST_WRITERS,
                                  forbidden=sum(WINDOWS_TRUST_FILE_MASKS), inherited=True, purpose="TRUST")
        if identity.volume_serial != entries[-1][2].volume_serial:
            raise BoundaryError("TRUST_VOLUME_UNSUPPORTED")
        checked = [*entries, (path, False, identity)]
        _check_names(checked, "TRUST")
        yield handle
        _check_names(checked, "TRUST")


def verify_trust_metadata():
    """Verify both fixed files without reading either payload."""
    _require_trust_process()
    with _held_directories(windows_trust_root(), purpose="TRUST") as entries:
        with _trusted_file(entries, _PINS, read_data=False), _trusted_file(entries, _POLICY, read_data=False):
            pass


def _read_handle(handle, limit):
    read_file = _api("kernel32", "ReadFile", w.BOOL, w.HANDLE, w.LPVOID, w.DWORD,
                     c.POINTER(w.DWORD), w.LPVOID)
    code = "TRUST_FILE_UNREADABLE"
    size = _file_info(handle, 1, _StandardInfo(), code).end_of_file
    if not 0 <= size <= limit:
        raise BoundaryError("TRUST_FILE_SIZE_UNSAFE")
    payload, count = c.create_string_buffer(size + 1), w.DWORD()
    _check(read_file(handle, payload, len(payload), c.byref(count), None), "TRUST_FILE_UNREADABLE")
    if count.value != size:
        raise BoundaryError(code)
    return payload.raw[:count.value]


def _read_fixed_file(name, limit):
    _require_trust_process()
    with _held_directories(windows_trust_root(), purpose="TRUST") as entries:
        with _trusted_file(entries, name, read_data=True) as handle:
            return _read_handle(handle, limit)


def load_authority_pins():
    """Read the exact USER-only pin contract from the checked file handle."""
    raw = _read_fixed_file(_PINS, 2048)

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate pin field")
        return result

    try:
        pins = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise BoundaryError("AUTHORITY_PINS_INVALID") from None
    if (not isinstance(pins, dict) or set(pins) != {"USER"} or not isinstance(pins["USER"], str)
            or not re.fullmatch(r"[a-f0-9]{64}", pins["USER"])):
        raise BoundaryError("AUTHORITY_PINS_INVALID")
    return pins


def read_provider_policy():
    """Return bytes of the fixed policy from the checked file handle."""
    return _read_fixed_file(_POLICY, 8192)


def read_runtime_pin():
    return _read_fixed_file("runtime-identity-pin.json", 2048)


def read_runtime_manifest():
    return _read_fixed_file("runtime-source-manifest.json", 2_000_000)


def read_run_enrollment():
    return _read_fixed_file("run-enrollment.json", 8192)


def current_state_root():
    """Resolve the user's profile using the Windows token, without environment variables."""
    _require_windows()
    process = _api("kernel32", "GetCurrentProcess", w.HANDLE)()
    open_token = _api("advapi32", "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, c.POINTER(w.HANDLE))
    profile = _api("userenv", "GetUserProfileDirectoryW", w.BOOL, w.HANDLE, w.LPWSTR, c.POINTER(w.DWORD))
    token, length = w.HANDLE(), w.DWORD()
    code = "STATE_PROFILE_UNAVAILABLE"
    _check(open_token(process, 8, c.byref(token)), code)
    try:
        profile(token, None, c.byref(length))
        _check(0 < length.value <= 32768, code)
        name = c.create_unicode_buffer(length.value)
        _check(profile(token, name, c.byref(length)), code)
        return Path(name.value) / ".llmall-live-canary"
    finally:
        _close(token)


@contextmanager
def _runtime_directory(entries, path):
    with _open_windows(path, _METADATA_READ | 1, _SHARE_READ, "CANDIDATE_RUNTIME_UNAVAILABLE") as handle:
        identity = trust_metadata(handle, directory=True, owners=_TRUST_WRITERS, writers=_TRUST_WRITERS,
                                  forbidden=sum(WINDOWS_TRUST_DIRECTORY_MASKS), inherited=True, purpose="TRUST")
        if identity.volume_serial != entries[-1][2].volume_serial:
            raise BoundaryError("CANDIDATE_RUNTIME_UNAVAILABLE")
        checked = [*entries, (path, True, identity)]
        _check_names(checked, "TRUST")
        yield checked
        _check_names(checked, "TRUST")


@contextmanager
def verified_runtime_tree(files):
    """Verify every file and reject unexpected executable/configuration paths."""
    _require_trust_process()
    expected = {}
    for relative, digest in files.items():
        *dirs, name = relative.split("/")
        scope = expected
        for directory in dirs:
            node = scope.setdefault(directory, {})
            if not isinstance(node, dict):
                raise BoundaryError("CANDIDATE_MANIFEST_INVALID")
            scope = node
        if name in scope:
            raise BoundaryError("CANDIDATE_MANIFEST_INVALID")
        scope[name] = (digest["bytes"], digest["sha256"])

    def verify(entries, scope):
        with os.scandir(entries[-1][0]) as members:
            if {entry.name for entry in members} != set(scope):
                raise BoundaryError("CANDIDATE_RUNTIME_INVENTORY_MISMATCH")
        for name, value in scope.items():
            if isinstance(value, dict):
                with _runtime_directory(entries, entries[-1][0] / name) as nested:
                    verify(nested, value)
            else:
                size, digest = value
                with _trusted_file(entries, name, read_data=True) as handle:
                    raw = _read_handle(handle, size)
                    if len(raw) != size or sha256(raw).hexdigest() != digest:
                        raise BoundaryError("CANDIDATE_FILE_HASH_MISMATCH")

    with _held_directories(windows_trust_root(), purpose="TRUST") as entries:
        with _runtime_directory(entries, windows_trust_root() / "runtime") as root:
            verify(root, expected)
            yield
