"""Native replay tests using only synthetic state under pytest's temp root."""

import ctypes
from ctypes import wintypes
import json
import multiprocessing
import os
import time

import pytest


pytestmark = pytest.mark.skipif(os.name != "nt", reason="native Windows replay boundary")

TASK = "bfc7948a-73e1-4ba5-a603-2477ccaa99b3"
RUN = "e87f87ad-cacc-4b6b-a5a5-dd0640275d8f"
SCOPE = "7" * 64
HEAD = "1" * 40
MANIFEST = "2" * 64
POLICY = "3" * 64
UNCLAIMED_MARKER = b'{"claimState":"UNCLAIMED","version":1}\n'


def anchor_file(root):
    return root.with_name(root.name + ".fixture-anchor.json")


def claim(root, *, scope=SCOPE, expires_at=None):
    from replay_boundary import claim_once

    anchor = json.loads(anchor_file(root).read_bytes())
    return claim_once(root, task_id=TASK, run_id=RUN, scope_sha256=scope,
                      candidate_head=HEAD, manifest_sha256=MANIFEST, policy_sha256=POLICY,
                      anchor=anchor, expires_at=int(time.time())+60 if expires_at is None else expires_at)


def outcome(root):
    from replay_boundary import ReplayError

    try:
        claim(root)
        return "CLAIMED"
    except ReplayError as error:
        return str(error)


def contend(root, ready, start, results):
    ready.put(True)
    if start.wait(20):
        results.put(outcome(root))


def file_identity(identity):
    return {"volumeSerial": identity.volume_serial, "fileId": identity.file_id.hex()}


def host_name():
    # Platform enrollment contract: physical DNS FQDN from Windows, not an environment value.
    name = ctypes.create_unicode_buffer(512)
    size = wintypes.DWORD(len(name))
    assert ctypes.windll.kernel32.GetComputerNameExW(7, name, ctypes.byref(size))
    return name.value.casefold()


def enroll(root):
    from test_windows_boundary import protect_fixture
    from windows_boundary import current_user_sid, private_state_directory, private_state_file

    root.mkdir()
    protect_fixture(root)
    directory = root / RUN
    directory.mkdir()
    journal = root / f"{RUN}.claim.jsonl"
    journal.touch()
    marker = directory / "claim.jsonl"
    marker.write_bytes(UNCLAIMED_MARKER)
    with (
        private_state_directory(root) as root_id,
        private_state_directory(directory) as run_id,
        private_state_file(journal) as (_, journal_id),
        private_state_file(marker) as (_, marker_id),
    ):
        enrollment = {
            "boundary": "ONE_HOST_ONE_PRINCIPAL_WITH_INTACT_STATE",
            "claimFile": file_identity(marker_id),
            "host": host_name(),
            "journalFile": file_identity(journal_id),
            "principalSid": current_user_sid(),
            "runDirectory": file_identity(run_id),
            "runId": RUN,
            "scopeSha256": SCOPE,
            "stateRoot": file_identity(root_id),
            "taskId": TASK,
            "version": 1,
        }
    header = json.dumps(enrollment, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    journal.write_bytes(header)
    anchor_file(root).write_text(json.dumps({
        **enrollment, "candidateHead": HEAD, "candidateManifestSha256": MANIFEST, "policySha256": POLICY,
    }))
    return root, directory, journal, marker, header


@pytest.fixture
def enrolled(tmp_path):
    return enroll(tmp_path / "synthetic-state")


def test_missing_state_root_fails_closed_without_creating_it(enrolled):
    root = enrolled[0]
    root.rename(root.with_name("parked-root"))
    assert outcome(root) == "STATE_ROOT_MISSING_OR_UNREADABLE"
    assert not root.exists()


def test_four_independent_windows_processes_admit_only_one(enrolled):
    root, _, journal, _, header = enrolled
    context = multiprocessing.get_context("spawn")
    ready, start, results = context.Queue(), context.Event(), context.Queue()
    processes = [context.Process(target=contend, args=(root, ready, start, results)) for _ in range(4)]
    try:
        for process in processes:
            process.start()
        for process in processes:
            assert ready.get(timeout=20) is True
        start.set()
        statuses = [results.get(timeout=20) for process in processes]
        for process in processes:
            process.join(timeout=20)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
        for queue in (ready, results):
            queue.close()
            queue.join_thread()

    assert statuses.count("CLAIMED") == 1
    assert set(statuses) <= {"CLAIMED", "CANARY_CLAIM_IN_PROGRESS", "CANARY_ALREADY_CLAIMED"}
    assert journal.read_bytes().removeprefix(header).count(b"\n") == 1
    print("native_windows_spawn_processes=4 admitted=1 refused=3 durable_claim_records=1")


def test_same_run_and_unknown_cost_are_never_retried(enrolled):
    root, directory, journal, marker, header = enrolled
    assert claim(root) == directory
    record = json.loads(journal.read_bytes().removeprefix(header))
    assert record == {
        "costUsd": "UNKNOWN_COST", "runId": RUN, "scopeSha256": SCOPE,
        "status": "CLAIMED", "taskId": TASK,
    }
    consumed = (journal.read_bytes(), marker.read_bytes())
    assert outcome(root) == "CANARY_ALREADY_CLAIMED"
    assert (journal.read_bytes(), marker.read_bytes()) == consumed


@pytest.mark.parametrize("consume_first", [False, True])
def test_missing_claim_file_in_existing_directory_denies(enrolled, consume_first):
    root, directory, journal, marker, _ = enrolled
    if consume_first:
        claim(root)
    marker.unlink()
    before = journal.read_bytes()
    assert directory.is_dir()
    assert outcome(root) == "STATE_FILE_MISSING_OR_UNREADABLE"
    assert journal.read_bytes() == before
    assert not marker.exists()


def test_missing_journal_denies_without_recreating_it(enrolled):
    root, directory, journal, marker, _ = enrolled
    claim(root)
    journal.unlink()
    assert directory.is_dir()
    assert outcome(root) == "STATE_FILE_MISSING_OR_UNREADABLE"
    assert not journal.exists()
    assert marker.is_file()


def test_missing_run_directory_cannot_hide_consumed_witness(enrolled):
    root, directory, journal, _, header = enrolled
    claim(root)
    directory.rename(root / "parked-state")
    assert outcome(root) == "STATE_ROOT_MISSING_OR_UNREADABLE"
    assert not directory.exists()
    assert b'"costUsd":"UNKNOWN_COST"' in journal.read_bytes().removeprefix(header)


def test_recreated_run_directory_cannot_reset_identity(enrolled):
    root, directory, _, marker, _ = enrolled
    claim(root)
    directory.rename(root / "parked-state")
    directory.mkdir()
    marker.write_bytes(UNCLAIMED_MARKER)
    assert outcome(root) == "CANARY_ENROLLMENT_STATE_IDENTITY_MISMATCH"


def test_original_claim_file_blocks_new_layout_from_resetting_run(enrolled):
    root, directory, journal, _, header = enrolled
    original_claim = directory / "claim.json"
    original_claim.write_bytes(b'{"status":"CLAIMED","costUsd":"UNKNOWN_COST"}')
    assert outcome(root) == "CANARY_LEGACY_CLAIM_PRESENT"
    assert journal.read_bytes() == header
    assert b'"status":"CLAIMED"' in original_claim.read_bytes()


@pytest.mark.parametrize("rewind", ["journal", "marker"])
def test_exactly_rewinding_one_consumed_artifact_cannot_reset_run(enrolled, rewind):
    root, _, journal, marker, header = enrolled
    claim(root)
    if rewind == "journal":
        journal.write_bytes(header)
    else:
        marker.write_bytes(UNCLAIMED_MARKER)
    assert outcome(root) == "CANARY_STATE_INCONSISTENT"


@pytest.mark.parametrize("field", ["host", "principalSid"])
def test_enrollment_for_another_host_or_principal_denies(enrolled, field):
    root, _, journal, _, header = enrolled
    enrollment = json.loads(header)
    enrollment[field] = "synthetic-other-identity"
    journal.write_text(json.dumps(enrollment, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")
    assert outcome(root) == "CANARY_STATE_INCONSISTENT"


def test_scope_change_denies_without_consuming_run(enrolled):
    from replay_boundary import ReplayError

    root, directory, journal, _, header = enrolled
    with pytest.raises(ReplayError, match="^CANARY_ENROLLMENT_SCOPE_MISMATCH$"):
        claim(root, scope="8" * 64)
    assert journal.read_bytes() == header
    assert claim(root) == directory


def test_malformed_record_never_recovers_to_virgin_state(enrolled):
    root, _, journal, _, header = enrolled
    journal.write_bytes(header + b'{"status":')
    assert outcome(root) == "CANARY_STATE_INCONSISTENT"


def test_journal_is_fsynced_before_marker_and_no_success_on_io_failure(enrolled, monkeypatch):
    root, _, journal, marker, header = enrolled
    calls = []
    real_sync = os.fsync

    def fail_first_sync(fd):
        calls.append(fd)
        if len(calls) == 1:
            raise OSError("synthetic flush failure")
        real_sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail_first_sync)
        assert outcome(root) == "CANARY_STATE_IO_FAILED"
    assert len(calls) == 1
    assert marker.read_bytes() == UNCLAIMED_MARKER
    assert b'"costUsd":"UNKNOWN_COST"' in journal.read_bytes().removeprefix(header)
    assert outcome(root) == "CANARY_STATE_INCONSISTENT"


def test_entire_root_rebuilt_with_new_locally_valid_header_does_not_match_anchor(enrolled):
    root = enrolled[0]
    protected = anchor_file(root).read_bytes()
    claim(root)
    root.rename(root.with_name("parked-root"))
    _, _, journal, marker, header = enroll(root)
    anchor_file(root).write_bytes(protected)
    before = (journal.read_bytes(), marker.read_bytes())
    assert before == (header, UNCLAIMED_MARKER)
    assert outcome(root) == "CANARY_ENROLLMENT_STATE_IDENTITY_MISMATCH"
    assert (journal.read_bytes(), marker.read_bytes()) == before


def test_protected_expiry_is_checked_before_any_append(enrolled):
    from replay_boundary import ReplayError

    root, _, journal, marker, header = enrolled
    with pytest.raises(ReplayError, match="^USER_APPROVAL_EXPIRED$"):
        claim(root, expires_at=1)
    assert (journal.read_bytes(), marker.read_bytes()) == (header, UNCLAIMED_MARKER)
