"""Fixed-root user enrollment and approval. The PowerShell entry points hold the runtime lease."""

from contextlib import ExitStack, contextmanager
import ctypes as c
from ctypes import wintypes as w
from hashlib import sha256
import hmac
import os
from pathlib import Path
import re
import sys
import time
from types import ModuleType
from uuid import uuid4


FIXED_ROOT = Path(r"C:\Program Files\llmall-canary")
PYTHON = FIXED_ROOT / "runtime/python/python.exe"
RUNNER = FIXED_ROOT / "runtime/app/evidence/canary/run_live_canary.py"
KEY_FILENAME = "user-key.dpapi"
KEY_BYTES = 32
KEY_LIMIT = 8192
EXPIRY_SECONDS = 300
# Existing user_key_store.ENTROPY, checked by the DPAPI round-trip test.
_KEY_ENTROPY = b"llmall-next40-USER-HMAC-v1"


class ToolError(ValueError):
    """A fixed public refusal code."""


class _SecurityAttributes(c.Structure):
    _fields_ = [("size", w.DWORD), ("descriptor", w.LPVOID), ("inherit_handle", w.BOOL)]


class _Blob(c.Structure):
    _fields_ = [("size", w.DWORD), ("data", c.POINTER(c.c_ubyte))]


class _IoStatus(c.Structure):
    _fields_ = [("status_or_pointer", w.LPVOID), ("information", c.c_size_t)]


class _KeyRenameInfo(c.Structure):
    _fields_ = [
        ("replace", w.DWORD), ("root", w.HANDLE), ("name_bytes", w.DWORD),
        ("name", c.c_wchar * (len(KEY_FILENAME) + 1)),
    ]


@contextmanager
def _state_parent(boundary, root, sid):
    """Pin the profile path before creating the private leaf."""
    root = boundary._local_path(root, "STATE")
    trusted = boundary._TRUST_WRITERS | {sid}
    entries = []
    with ExitStack() as stack:
        for path in reversed(root.parents):
            handle = stack.enter_context(boundary._open_windows(
                path, boundary._METADATA_READ | 1, boundary._SHARE_READ, "STATE_PROFILE_UNAVAILABLE"))
            identity = boundary.trust_metadata(
                handle, directory=True, owners=trusted, writers=trusted,
                forbidden=boundary._ANCESTOR_RISK, inherited=False, purpose="STATE",
            )
            if entries and identity.volume_serial != entries[0][2].volume_serial:
                raise ToolError("STATE_VOLUME_UNSUPPORTED")
            entries.append((path, True, identity))
        boundary._check_names(entries, "STATE")
        yield
        boundary._check_names(entries, "STATE")


@contextmanager
def _private_security(boundary, sid):
    """Create with a protected DACL, explicit owner and no inherited access."""
    descriptor = w.LPVOID()
    convert = boundary._api(
        "advapi32", "ConvertStringSecurityDescriptorToSecurityDescriptorW", w.BOOL,
        w.LPCWSTR, w.DWORD, c.POINTER(w.LPVOID), c.POINTER(w.DWORD),
    )
    acl = f"O:{sid}D:P(A;;FA;;;SY)(A;;FA;;;{sid})"
    if not convert(acl, 1, c.byref(descriptor), None):
        raise ToolError("STATE_ACL_CREATION_FAILED")
    try:
        yield _SecurityAttributes(c.sizeof(_SecurityAttributes), descriptor, False)
    finally:
        boundary._free(descriptor)


def _create_private_root(boundary, root, sid):
    create = boundary._api("kernel32", "CreateDirectoryW", w.BOOL, w.LPCWSTR, w.LPVOID)
    with _state_parent(boundary, root, sid), _private_security(boundary, sid) as attributes:
        if not create(str(root), c.byref(attributes)) and c.get_last_error() != 183:
            raise ToolError("STATE_DIRECTORY_CREATION_FAILED")


def _protect_random_key(boundary):
    """Protect 256 random bits with the immutable Runner's CurrentUser entropy."""
    key = bytearray(KEY_BYTES)
    key_buffer = (c.c_ubyte * KEY_BYTES).from_buffer(key)
    entropy = (c.c_ubyte * len(_KEY_ENTROPY)).from_buffer_copy(_KEY_ENTROPY)
    random_bytes = boundary._api("bcrypt", "BCryptGenRandom", w.LONG, w.HANDLE,
                                 c.POINTER(c.c_ubyte), w.ULONG, w.ULONG)
    protect = boundary._api(
        "crypt32", "CryptProtectData", w.BOOL, c.POINTER(_Blob), w.LPCWSTR, c.POINTER(_Blob),
        w.LPVOID, w.LPVOID, w.DWORD, c.POINTER(_Blob),
    )
    wrapped = _Blob()
    try:
        if random_bytes(None, key_buffer, len(key), 2) != 0:  # BCRYPT_USE_SYSTEM_PREFERRED_RNG
            raise ToolError("USER_KEY_GENERATION_FAILED")
        plain = _Blob(len(key), key_buffer)
        optional = _Blob(len(entropy), entropy)
        # CRYPTPROTECT_UI_FORBIDDEN only. Absence of CRYPTPROTECT_LOCAL_MACHINE implies CurrentUser.
        if not protect(c.byref(plain), None, c.byref(optional), None, None, 1, c.byref(wrapped)):
            raise ToolError("USER_KEY_PROTECTION_FAILED")
        if not wrapped.data or not 0 < wrapped.size <= KEY_LIMIT:
            raise ToolError("USER_KEY_PROTECTION_FAILED")
        return c.string_at(wrapped.data, wrapped.size), sha256(key).hexdigest()
    finally:
        c.memset(key_buffer, 0, len(key))
        if wrapped.data:
            boundary._free(wrapped.data)


def _publish_private_key(boundary, path, sid, payload):
    create = boundary._api(
        "kernel32", "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD,
        w.LPVOID, w.DWORD, w.DWORD, w.HANDLE,
    )
    write = boundary._api("kernel32", "WriteFile", w.BOOL, w.HANDLE, w.LPVOID,
                          w.DWORD, c.POINTER(w.DWORD), w.LPVOID)
    flush = boundary._api("kernel32", "FlushFileBuffers", w.BOOL, w.HANDLE)
    rename = boundary._api("ntdll", "NtSetInformationFile", w.LONG, w.HANDLE, c.POINTER(_IoStatus),
                           w.LPVOID, w.ULONG, c.c_int)
    with _private_security(boundary, sid) as attributes:
        handle = create(str(path), boundary._GENERIC_WRITE | boundary._METADATA_READ | boundary._DELETE, 0,
                        c.byref(attributes), 1, boundary.WINDOWS_TRUST_OPEN_FLAGS, None)  # CREATE_NEW
    if handle == boundary._BAD_HANDLE:
        raise ToolError("USER_KEY_TEMP_CREATION_FAILED")
    try:
        boundary.trust_metadata(handle, directory=False, owners={sid}, writers={sid, boundary._SYSTEM},
                                forbidden=0xFFFFFFFF, inherited=True, purpose="STATE")
        size = w.DWORD()
        buffer = c.create_string_buffer(payload)
        if not write(handle, buffer, len(payload), c.byref(size), None) or size.value != len(payload):
            raise ToolError("USER_KEY_WRITE_FAILED")
        if not flush(handle):
            raise ToolError("USER_KEY_WRITE_FAILED")
        # A simple native name publishes in the same directory while its no-delete handle stays held.
        # Replacement is disabled and the already-open temporary handle supplies source identity.
        info = _KeyRenameInfo(0, None, len(KEY_FILENAME.encode("utf-16-le")), KEY_FILENAME)
        status = rename(handle, c.byref(_IoStatus()), c.byref(info), c.sizeof(info), 10)  # FileRenameInformation
        if status & 0xFFFFFFFF == 0xC0000035:  # STATUS_OBJECT_NAME_COLLISION
            raise ToolError("USER_KEY_ALREADY_EXISTS")
        if status != 0:
            raise ToolError("USER_KEY_PUBLICATION_FAILED")
    finally:
        boundary._close(handle)
        path.unlink(missing_ok=True)


def initialize_state(boundary, root, sid):
    if boundary.current_user_sid() != sid:
        raise ToolError("USER_ACCOUNT_MISMATCH")
    _create_private_root(boundary, root, sid)
    with boundary.private_state_directory(root):
        target = root / KEY_FILENAME
        try:
            target.lstat()
        except FileNotFoundError:
            pass
        else:
            raise ToolError("USER_KEY_ALREADY_EXISTS")
        payload, fingerprint = _protect_random_key(boundary)
        _publish_private_key(boundary, root / f".next40-key-{uuid4().hex}.tmp", sid, payload)
        with boundary.private_state_file(target):
            pass
    return fingerprint


def _receipt(runner, scope, audit, seconds):
    return runner.canonical({
        **scope,
        "chatgptReviewSha256": sha256(audit).hexdigest(),
        "decision": "AUTHORIZE_CANARY",
        "expires": int(time.time()) + seconds,
        "role": "USER_APPROVAL",
    })


def prepare_scope(runner, frozen, identity, audit, policy):
    scope = {
        **runner.provider_policy_fields(frozen, identity.head),
        "candidateManifestSha256": identity.manifest_sha256,
        "policySha256": sha256(policy).hexdigest(),
    }
    # The Runner enforces canonical review bytes, scope and exact fixed policy before any prompt.
    _, binding = runner._approval_scope(frozen, identity, audit, _receipt(runner, scope, audit, 60), lambda: policy)
    return scope, binding


def _confirm(phrase, reader, display):
    display.write(f"Type exactly {phrase}\n> ")
    display.flush()
    if reader.readline(len(phrase) + 2) != phrase + "\n":
        raise ToolError("USER_CONFIRMATION_REQUIRED")


def confirm_scope(scope, audit, reader, display):
    audit_digest = sha256(audit).hexdigest()
    for key in ("taskId", "runId", "candidateHead", "candidateManifestSha256", "provider",
                "modelAlias", "modelVersion", "endpoint", "policySha256"):
        display.write(f"{key} = {scope[key]}\n")
    for index, digest in enumerate(scope["requestSha256"], 1):
        display.write(f"request {index:02d} SHA-256 = {digest}\n")
    for key, value in scope["limits"].items():
        display.write(f"{key} = {value}\n")
    display.write(f"ChatGPT conversation audit SHA-256 = {audit_digest}\n")
    display.write("Verify this audit against the independently reviewed conversation before authorizing.\n")
    _confirm(f"AUTHORIZE {scope['runId']} {audit_digest[:12]}", reader, display)


def sign_scope(runner, frozen, identity, audit, policy, scope, key, pins):
    approval = _receipt(runner, scope, audit, EXPIRY_SECONDS)
    runner._approval_scope(frozen, identity, audit, approval, lambda: policy)
    mac = hmac.new(key, approval, sha256).hexdigest()
    runner._verify_user(approval, mac, key, lambda: pins)
    return {"userApproval": approval.decode("utf-8"), "userMac": mac}


def _read_review(boundary, path):
    path = boundary._local_path(path, "CHATGPT_REVIEW")
    with boundary._open_windows(path, boundary._GENERIC_READ, boundary._SHARE_READ,
                                "CHATGPT_REVIEW_UNAVAILABLE") as handle:
        boundary._identity(handle, directory=False, purpose="CHATGPT_REVIEW")
        return boundary._read_handle(handle, 8192)


@contextmanager
def _human_console():
    # A hidden, standalone console may expose CONIN/CONOUT too. Require a shared shell console.
    kernel = c.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    get_processes = kernel.GetConsoleProcessList
    get_processes.argtypes = [c.POINTER(w.DWORD), w.DWORD]
    get_processes.restype = w.DWORD
    processes = (w.DWORD * 2)()
    if get_processes(processes, len(processes)) < 2:
        raise ToolError("USER_CONSOLE_REQUIRED")
    # CONIN$ and CONOUT$ are separate from piped receipt output.
    try:
        with ExitStack() as stack:
            reader = stack.enter_context(open("CONIN$", encoding="ascii"))
            display = stack.enter_context(open("CONOUT$", "w", encoding="ascii"))
            if not reader.isatty() or not display.isatty():
                raise ToolError("USER_CONSOLE_REQUIRED")
            yield reader, display
    except (OSError, UnicodeError):
        raise ToolError("USER_CONSOLE_REQUIRED") from None


def _approve(runner, boundary, identity, state_root, review_path):
    frozen = runner.load_frozen(identity.application_root)
    audit = _read_review(boundary, review_path)
    policy = boundary.read_provider_policy()
    scope, binding = prepare_scope(runner, frozen, identity, audit, policy)
    replay = runner._runtime_module(identity, "replay_boundary")
    keys = runner._runtime_module(identity, "user_key_store")
    anchor = runner.canonical_record(boundary.read_run_enrollment(), "CANARY_ENROLLMENT_INVALID")
    replay.validate_anchor(anchor, binding)
    pins = boundary.load_authority_pins()
    with _human_console() as (reader, display):
        confirm_scope(scope, audit, reader, display)
    with boundary.private_state_directory(state_root) as state_identity:
        replay.verify_state_root(anchor, state_identity)
        with keys.read_user_key(state_root, anchor["principalSid"]) as key:
            return sign_scope(runner, frozen, identity, audit, policy, scope, key, pins)


def _load_runner():
    # The PowerShell verifier has validated and held this exact fixed file before Python starts.
    module = ModuleType("canary_user_verified_runner")
    module.__file__ = str(RUNNER)
    sys.modules[module.__name__] = module
    with RUNNER.open("rb") as stream:
        raw = stream.read(131_073)
    if len(raw) > 131_072:
        raise ToolError("CANDIDATE_MODULE_INVALID")
    exec(compile(raw, str(RUNNER), "exec", dont_inherit=True), module.__dict__)
    return module


def main(arguments):
    try:
        if (os.name != "nt" or Path(__file__) != FIXED_ROOT / "canary_user_tool.py"
                or Path(sys.executable) != PYTHON or not sys.flags.isolated
                or not sys.dont_write_bytecode or not sys.flags.no_site):
            raise ToolError("USER_TOOL_FIXED_INSTALL_REQUIRED")
        if len(arguments) not in (3, 4):
            raise ToolError("USER_TOOL_ARGUMENT_INVALID")
        mode, expected_head, expected_manifest, *extra = arguments
        if (mode, len(extra)) not in (("initialize", 0), ("approve", 1)):
            raise ToolError("USER_TOOL_ARGUMENT_INVALID")
        runner = _load_runner()
        with runner._verified_identity() as (identity, boundary):
            if (identity.head, identity.manifest_sha256) != (expected_head, expected_manifest):
                raise ToolError("USER_TOOL_RUNTIME_IDENTITY_CHANGED")
            state_root = boundary.current_state_root()
            if mode == "initialize":
                with _human_console() as (reader, display):
                    display.write("Create a new CurrentUser canary key in the private Windows profile.\n")
                    _confirm("INITIALIZE CANARY USER", reader, display)
                output = initialize_state(boundary, state_root, boundary.current_user_sid())
            else:
                output = runner.canonical(_approve(runner, boundary, identity, state_root, extra[0])).decode("utf-8")
        print(output)
        return 0
    except (Exception, KeyboardInterrupt) as error:
        code = str(error)
        print(code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", code) else "USER_TOOL_REFUSED", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
