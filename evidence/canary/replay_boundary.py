"""One-way local consumption of a pre-enrolled Windows canary run."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import time

from windows_boundary import BoundaryError, current_user_sid, private_state_directory, private_state_file


BOUNDARY = "ONE_HOST_ONE_PRINCIPAL_WITH_INTACT_STATE"
_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_UNCLAIMED_MARKER = b'{"claimState":"UNCLAIMED","version":1}\n'
_CONSUMED_MARKER = b'{"claimState":"CONSUMED"}\n'
_ERROR_SHARING_VIOLATION = 32
_COMPUTER_NAME_PHYSICAL_DNS_FULLY_QUALIFIED = 7


class ReplayError(ValueError):
    """A refusal code safe for the caller to record."""


def _canonical_line(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"


def _host_name():
    get_computer_name = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800).GetComputerNameExW
    get_computer_name.argtypes = [ctypes.c_int, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    get_computer_name.restype = wintypes.BOOL
    name = ctypes.create_unicode_buffer(512)
    length = wintypes.DWORD(len(name))
    if not get_computer_name(_COMPUTER_NAME_PHYSICAL_DNS_FULLY_QUALIFIED, name, ctypes.byref(length)):
        raise ReplayError("CANARY_HOST_IDENTITY_UNAVAILABLE")
    if not name.value:
        raise ReplayError("CANARY_HOST_IDENTITY_UNAVAILABLE")
    return name.value.casefold()


def _identity(identity):
    return {"volumeSerial": identity.volume_serial, "fileId": identity.file_id.hex()}


def _read_bounded(fd, expected_max):
    size = os.fstat(fd).st_size
    if size > expected_max:
        raise ReplayError("CANARY_STATE_INCONSISTENT")
    data = os.read(fd, size)
    if len(data) != size:
        raise ReplayError("CANARY_STATE_INCONSISTENT")
    return data


def _append_durable(fd, record):
    os.lseek(fd, 0, os.SEEK_END)
    if os.write(fd, record) != len(record):
        raise ReplayError("CANARY_STATE_IO_FAILED")
    os.fsync(fd)


def _reject_legacy_claim(run_directory):
    try:
        (run_directory / "claim.json").lstat()
    except FileNotFoundError:
        return
    raise ReplayError("CANARY_LEGACY_CLAIM_PRESENT")


def validate_anchor(anchor, binding):
    """Validate protected enrollment without mutating state or accepting a caller-selected file."""
    identities = {"stateRoot", "runDirectory", "journalFile", "claimFile"}
    if type(anchor) is not dict or set(anchor) != set(binding) | identities | {
        "host", "principalSid", "boundary", "version",
    } or type(anchor["version"]) is not int or anchor["version"] != 1 or anchor["boundary"] != BOUNDARY:
        raise ReplayError("CANARY_ENROLLMENT_INVALID")
    if any(anchor[field] != value for field, value in binding.items()):
        raise ReplayError("CANARY_ENROLLMENT_SCOPE_MISMATCH")
    if anchor["principalSid"] != current_user_sid():
        raise ReplayError("USER_ACCOUNT_MISMATCH")
    if anchor["host"] != _host_name():
        raise ReplayError("CANARY_ENROLLMENT_HOST_MISMATCH")
    for field in identities:
        item = anchor[field]
        if (type(item) is not dict or set(item) != {"volumeSerial", "fileId"}
                or type(item["volumeSerial"]) is not int or not 0 <= item["volumeSerial"] < 2**64
                or type(item["fileId"]) is not str or not re.fullmatch(r"[a-f0-9]{32}", item["fileId"])):
            raise ReplayError("CANARY_ENROLLMENT_INVALID")


def verify_state_root(anchor, identity):
    if anchor["stateRoot"] != _identity(identity):
        raise ReplayError("CANARY_ENROLLMENT_STATE_IDENTITY_MISMATCH")


def claim_once(root: Path, *, task_id: str, run_id: str, scope_sha256: str,
               candidate_head: str, manifest_sha256: str, policy_sha256: str, anchor: dict,
               expires_at: int) -> Path:
    """Return the pre-enrolled run path after persisting its only successful claim.

    Both files and both directories must already exist. The journal and marker
    are checked and held exclusively until both writes have been flushed.
    """
    if os.name != "nt":
        raise ReplayError("CANARY_NATIVE_WINDOWS_REQUIRED")
    if any(type(value) is not str or pattern.fullmatch(value) is None for pattern, value in (
        (_ID, task_id), (_ID, run_id), (_DIGEST, scope_sha256),
        (re.compile(r"[0-9a-f]{40}"), candidate_head), (_DIGEST, manifest_sha256), (_DIGEST, policy_sha256),
    )):
        raise ReplayError("CANARY_CLAIM_SCOPE_INVALID")

    binding = {"taskId": task_id, "runId": run_id, "scopeSha256": scope_sha256}
    protected_binding = {**binding, "candidateHead": candidate_head,
                         "candidateManifestSha256": manifest_sha256, "policySha256": policy_sha256}
    run_directory = root / run_id
    journal_file = root / f"{run_id}.claim.jsonl"
    marker_file = run_directory / "claim.jsonl"
    try:
        validate_anchor(anchor, protected_binding)
        with (
            private_state_directory(root) as root_identity,
            private_state_file(journal_file, writable=True) as (journal, journal_identity),
            private_state_directory(run_directory) as run_identity,
            private_state_file(marker_file, writable=True) as (marker, marker_identity),
        ):
            _reject_legacy_claim(run_directory)
            enrollment = {
                **binding,
                "version": 1,
                "boundary": BOUNDARY,
                "host": _host_name(),
                "principalSid": current_user_sid(),
                "stateRoot": _identity(root_identity),
                "runDirectory": _identity(run_identity),
                "journalFile": _identity(journal_identity),
                "claimFile": _identity(marker_identity),
            }
            if any(anchor[key] != value for key, value in enrollment.items()):
                raise ReplayError("CANARY_ENROLLMENT_STATE_IDENTITY_MISMATCH")
            enrollment = _canonical_line(enrollment)
            record = _canonical_line({**binding, "status": "CLAIMED", "costUsd": "UNKNOWN_COST"})
            spent_journal = enrollment + record
            spent_marker = _UNCLAIMED_MARKER + _CONSUMED_MARKER
            state = (_read_bounded(journal, len(spent_journal)), _read_bounded(marker, len(spent_marker)))
            if state == (spent_journal, spent_marker):
                raise ReplayError("CANARY_ALREADY_CLAIMED")
            if state != (enrollment, _UNCLAIMED_MARKER):
                raise ReplayError("CANARY_STATE_INCONSISTENT")

            # Record the irreversible consumption first. A failure before the
            # marker flush leaves disagreement, which future calls refuse.
            if type(expires_at) is not int or expires_at <= time.time():
                raise ReplayError("USER_APPROVAL_EXPIRED")
            _append_durable(journal, record)
            _append_durable(marker, _CONSUMED_MARKER)
    except BoundaryError as error:
        if error.winerror == _ERROR_SHARING_VIOLATION:
            raise ReplayError("CANARY_CLAIM_IN_PROGRESS") from None
        raise ReplayError(str(error)) from None
    except OSError:
        raise ReplayError("CANARY_STATE_IO_FAILED") from None
    return run_directory
