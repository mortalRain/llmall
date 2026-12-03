"""Exercise Windows ACL and sharing behavior only on pytest-owned temporary objects."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

try:
    import windows_boundary as boundary
except ModuleNotFoundError:
    boundary = None

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Native fixture")


def _api(dll, name, result, *args):
    fn = getattr(ctypes.WinDLL(dll, use_last_error=True), name)
    fn.argtypes = args
    fn.restype = result
    return fn


def protect_fixture(path, *, ordinary_mask=0, reader=False):
    """Apply a private DACL only to an object owned by a test's TEMP fixture."""
    sid = boundary.current_user_sid()
    inherit = "OICI" if path.is_dir() else ""
    sddl = f"D:P(A;{inherit};FA;;;{sid})(A;{inherit};FA;;;SY)"
    if ordinary_mask:
        sddl += f"(A;;0x{ordinary_mask:x};;;BU)"
    if reader:
        sddl += "(A;;FR;;;BU)"
    pointer = wintypes.LPVOID
    convert = _api("advapi32", "ConvertStringSecurityDescriptorToSecurityDescriptorW",
                   wintypes.BOOL, wintypes.LPCWSTR, wintypes.DWORD,
                   ctypes.POINTER(pointer), ctypes.POINTER(wintypes.DWORD))
    set_security = _api("advapi32", "SetFileSecurityW", wintypes.BOOL,
                        wintypes.LPCWSTR, wintypes.DWORD, pointer)
    free = _api("kernel32", "LocalFree", pointer, pointer)
    descriptor = pointer()
    if not convert(sddl, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not set_security(str(path), 0x80000004, descriptor):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        free(descriptor)


@pytest.fixture
def state_root(tmp_path):
    assert boundary is not None, "Windows handle boundary module missing"
    root = tmp_path / "state"
    root.mkdir()
    protect_fixture(root)
    return root


@pytest.fixture
def trust_root(tmp_path, monkeypatch):
    assert boundary is not None, "Windows handle boundary module missing"
    protect_fixture(tmp_path)
    root = tmp_path / "llmall-canary"
    root.mkdir()
    protect_fixture(root)
    # TEMP objects are current-user owned. Keep all native open and ACL behavior real.
    monkeypatch.setattr(boundary, "_TRUST_ROOT", root)
    monkeypatch.setattr(boundary, "_TRUST_WRITERS", boundary._TRUST_WRITERS | {boundary.current_user_sid()})
    return root


def test_state_guard_conserves_existing_identity_and_allows_child_creation(state_root):
    with boundary.private_state_directory(state_root) as first:
        child = state_root / "child"
        child.mkdir()
        assert child.is_dir()
    with boundary.private_state_directory(state_root) as second:
        assert first == second
        assert second.volume_serial > 0 and len(second.file_id) == 16


@pytest.mark.parametrize("mask", [
    pytest.param(0x1F01FF, id="broad-existing-state-ACL"),
    pytest.param(0x40, id="ordinary-DELETE_CHILD"),
    pytest.param(0x4, id="ordinary-ADD_SUBDIRECTORY"),
    pytest.param(0x40000, id="ordinary-WRITE_DAC"),
    pytest.param(0x80000, id="ordinary-WRITE_OWNER"),
    pytest.param(0x1, id="ordinary-LIST_DIRECTORY"),
])
def test_existing_state_root_with_ordinary_ace_is_refused(state_root, mask):
    protect_fixture(state_root, ordinary_mask=mask)
    with pytest.raises(boundary.BoundaryError, match="^STATE_ACL_UNSAFE$"):
        with boundary.private_state_directory(state_root):
            pytest.fail("state with broad ACL was opened")


def test_state_parent_with_ordinary_delete_child_is_refused(state_root):
    protect_fixture(state_root.parent, ordinary_mask=0x40)
    with pytest.raises(boundary.BoundaryError, match="^STATE_ACL_UNSAFE$"):
        with boundary.private_state_directory(state_root):
            pytest.fail("state with a removable name was opened")


def test_state_missing_root_is_not_created(state_root):
    state_root.rmdir()
    with pytest.raises(boundary.BoundaryError, match="^STATE_ROOT_MISSING_OR_UNREADABLE$") as error:
        with boundary.private_state_directory(state_root):
            pytest.fail("missing state was opened")
    assert error.value.winerror in {2, 3}
    assert not state_root.exists()


def test_state_file_fd_remains_exclusive(state_root):
    journal = state_root / "journal"
    journal.write_bytes(b"fixture")
    with boundary.private_state_file(journal, writable=True) as (fd, identity):
        assert os.read(fd, 100) == b"fixture"
        os.write(fd, b"-record")
        os.fsync(fd)
        with pytest.raises(boundary.BoundaryError, match="^STATE_FILE_MISSING_OR_UNREADABLE$") as error:
            with boundary.private_state_file(journal, writable=True):
                pytest.fail("concurrent writer entered guard")
        assert error.value.winerror == 32
    with boundary.private_state_file(journal) as (fd, checked_identity):
        assert checked_identity == identity
        assert os.read(fd, 100) == b"fixture-record"


def test_state_file_sha_equivalent_hardlink_is_refused(state_root):
    journal = state_root / "journal"
    journal.write_bytes(b"fixture")
    os.link(journal, state_root / "alias")
    with pytest.raises(boundary.BoundaryError, match="^STATE_FILE_IDENTITY_UNSAFE$"):
        with boundary.private_state_file(journal):
            pytest.fail("multiply linked state was opened")


def test_missing_fixed_trust_directory_refuses_pin_read(trust_root):
    trust_root.rmdir()
    with pytest.raises(boundary.BoundaryError, match="^TRUST_ROOT_MISSING_OR_UNREADABLE$") as error:
        boundary.load_authority_pins()
    assert error.value.winerror in {2, 3}
    assert not trust_root.exists()


def test_missing_fixed_pin_file_refuses_pin_read(trust_root):
    with pytest.raises(boundary.BoundaryError, match="^TRUST_FILE_MISSING_OR_UNREADABLE$") as error:
        boundary.load_authority_pins()
    assert error.value.winerror in {2, 3}


def test_trust_loads_user_pin_and_policy_without_environment_override(trust_root, monkeypatch):
    pin_file = trust_root / "approval-authority-pins.json"
    pin_file.write_text(json.dumps({"USER": "a" * 64}), encoding="utf-8")
    policy_file = trust_root / "provider-policy.json"
    policy_file.write_bytes(b'{"synthetic":"protected-policy"}')
    monkeypatch.setenv("ProgramFiles", str(trust_root.parent / "unused"))
    monkeypatch.setenv("CANARY_PROVIDER_POLICY", str(pin_file))
    assert boundary.load_authority_pins() == {"USER": "a" * 64}
    assert boundary.read_provider_policy() == b'{"synthetic":"protected-policy"}'
    assert boundary.verify_trust_metadata() is None


def test_pin_duplicate_keys_refused(trust_root):
    pin_file = trust_root / "approval-authority-pins.json"
    pin_file.write_text('{"USER":"' + "a" * 64 + '","USER":"' + "a" * 64 + '"}', encoding="utf-8")
    with pytest.raises(boundary.BoundaryError, match="^AUTHORITY_PINS_INVALID$"):
        boundary.load_authority_pins()


def test_trust_pin_with_ordinary_write_dac_is_refused(trust_root):
    pin_file = trust_root / "approval-authority-pins.json"
    pin_file.write_text(json.dumps({"USER": "a" * 64}), encoding="utf-8")
    protect_fixture(pin_file, ordinary_mask=0x40000)
    with pytest.raises(boundary.BoundaryError, match="^TRUST_ACL_UNSAFE$"):
        boundary.load_authority_pins()


def test_trust_rejects_ordinary_owned_pin_when_only_privileged_owners_are_allowed(trust_root, monkeypatch):
    pin_file = trust_root / "approval-authority-pins.json"
    pin_file.write_text(json.dumps({"USER": "a" * 64}), encoding="utf-8")
    allowed_directory_owner = boundary.current_user_sid()
    before = boundary.trust_metadata

    def strictly_owned(handle, **kwargs):
        if not kwargs["directory"]:
            kwargs["owners"] = kwargs["owners"] - {allowed_directory_owner}
        return before(handle, **kwargs)

    monkeypatch.setattr(boundary, "trust_metadata", strictly_owned)
    with pytest.raises(boundary.BoundaryError, match="^TRUST_OWNER_UNSAFE$"):
        boundary.load_authority_pins()


def test_junction_in_ancestor_chain_is_refused(state_root):
    junction = state_root.parent / "junction"
    cmd = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
    result = subprocess.run([str(cmd), "/d", "/c", "mklink", "/J", str(junction), str(state_root)],
                            capture_output=True, check=False, timeout=10)
    assert result.returncode == 0, "TEMP junction creation failed"
    try:
        leaf = state_root / "leaf"
        leaf.mkdir()
        with pytest.raises(boundary.BoundaryError, match="^STATE_REPARSE_POINT$"):
            with boundary.private_state_directory(junction / "leaf"):
                pytest.fail("guard traversed junction")
    finally:
        junction.rmdir()


def test_trust_namespace_cannot_be_swapped_between_directory_check_and_pin_open(trust_root, monkeypatch):
    pin_file = trust_root / "approval-authority-pins.json"
    pin_file.write_text(json.dumps({"USER": "a" * 64}), encoding="utf-8")
    replacement = trust_root.parent / "replacement"
    replacement.mkdir()
    (replacement / pin_file.name).write_text(json.dumps({"USER": "b" * 64}), encoding="utf-8")
    open_native = boundary._open_windows
    attempted = []

    def after_parent_check(path, *args, **kwargs):
        if path == pin_file:
            with pytest.raises(OSError) as error:
                os.replace(trust_root, trust_root.parent / "moved-trust")
            attempted.append(error.value.winerror)
            assert replacement.is_dir()
        return open_native(path, *args, **kwargs)

    monkeypatch.setattr(boundary, "_open_windows", after_parent_check)
    assert boundary.load_authority_pins() == {"USER": "a" * 64}
    assert attempted and set(attempted) <= {5, 32}


def test_trust_pin_is_read_on_retained_handle_after_rename_and_write_attempt(trust_root, monkeypatch):
    pin_file = trust_root / "approval-authority-pins.json"
    pin_file.write_text(json.dumps({"USER": "a" * 64}), encoding="utf-8")
    replacement = trust_root / "replacement.json"
    replacement.write_text(json.dumps({"USER": "b" * 64}), encoding="utf-8")
    read = boundary._read_handle
    metadata = boundary.trust_metadata
    checked_handles = []
    attempted = []

    def remember_validated(handle, **kwargs):
        found = metadata(handle, **kwargs)
        if not kwargs["directory"]:
            checked_handles.append(handle)
        return found

    def after_file_check(handle, limit):
        assert checked_handles == [handle]
        with pytest.raises(OSError) as rename_error:
            os.replace(replacement, pin_file)
        with pytest.raises(boundary.BoundaryError) as write_error:
            with boundary._open_windows(pin_file, 0x40000000, 7, "TEMP_WRITER_DENIED"):
                pytest.fail("write handle permitted while verified read handle was held")
        attempted.extend((rename_error.value.winerror, write_error.value.winerror))
        return read(handle, limit)

    monkeypatch.setattr(boundary, "trust_metadata", remember_validated)
    monkeypatch.setattr(boundary, "_read_handle", after_file_check)
    assert boundary.load_authority_pins() == {"USER": "a" * 64}
    assert len(attempted) == 2 and set(attempted) <= {5, 32}
