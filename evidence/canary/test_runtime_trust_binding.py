"""Offline tests for the fixed-runtime approval boundary."""
import inspect

import pytest

import run_live_canary as runner


def test_public_authorize_has_no_head_or_plaintext_key_argument():
    assert set(inspect.signature(runner.authorize).parameters) == {
        "review_record", "user_approval", "user_mac",
    }


def test_approval_preflight_exists_but_live_gate_is_unchanged():
    assert callable(getattr(runner, "approval_preflight", None))
    with pytest.raises(runner.Refusal, match="^LIVE_TRUST_REVIEW_PENDING$"):
        runner.live_run(None, None)


import ctypes as c
from ctypes import wintypes as w
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
import time

import replay_boundary as replay
import runtime_identity as runtime
import user_key_store as key_store
import windows_boundary as boundary
from test_windows_boundary import trust_root


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows native trust fixture")
HEAD = "3" * 40


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _install_fixture(trust):
    root = trust / "runtime"
    files = {}
    for name in runtime.REQUIRED:
        source = runner.ROOT / name.removeprefix("app/")
        if name.startswith("app/"):
            raw = source.read_bytes()
        elif name == "python/python312._pth":
            raw = runtime.PYTHON_PATH_FILE
        else:
            raw = b"synthetic runtime file: " + name.encode()
        _write(root / name, raw)
        files[name] = {"sha256": sha256(raw).hexdigest(), "bytes": len(raw)}
    manifest = {"version": 1, "baselineHead": runtime.BASELINE, "candidateHead": HEAD, "files": files}
    raw_manifest = _write_contract(trust, manifest)
    return root, manifest, sha256(raw_manifest).hexdigest()


def _write_contract(trust, manifest, pin_head=HEAD):
    raw = runtime.canonical(manifest)
    _write(trust / "runtime-source-manifest.json", raw)
    _write(trust / "runtime-identity-pin.json", runtime.canonical({
        "candidateHead": pin_head, "manifestSha256": sha256(raw).hexdigest(),
    }))
    return raw


@pytest.fixture
def sandbox(trust_root, monkeypatch):
    root, manifest, digest = _install_fixture(trust_root)

    def verify_fixture_context(install, runner_path):
        assert install == root and runner_path == root / runtime.RUNNER

    monkeypatch.setattr(runtime, "_require_execution_context", verify_fixture_context)
    location = root / runtime.RUNNER
    return root, manifest, digest, location


def test_correct_candidate_and_full_inventory(sandbox):
    root, manifest, digest, location = sandbox
    with runtime.verified_runtime(location) as identity:
        assert (identity.head, identity.manifest_sha256, identity.application_root) == (HEAD, digest, root / "app")
        assert set(identity.file_sha256) == set(manifest["files"])


@pytest.mark.parametrize("relative", sorted(runtime.REQUIRED))
def test_runtime_file_mutations_are_rejected(sandbox, relative):
    root, _, _, location = sandbox
    path = root / relative
    raw = path.read_bytes()
    path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    with pytest.raises(runtime.IdentityError, match="CANDIDATE_FILE_HASH_MISMATCH"):
        with runtime.verified_runtime(location):
            pytest.fail("mutated runtime admitted")


def test_modified_manifest_without_pin_update(sandbox):
    root, _, _, location = sandbox
    raw = root.parent / "runtime-source-manifest.json"
    raw.write_bytes(raw.read_bytes() + b" ")
    with pytest.raises(runtime.IdentityError, match="CANDIDATE_MANIFEST_HASH_MISMATCH"):
        with runtime.verified_runtime(location):
            pytest.fail("changed manifest admitted")


def test_manifest_and_protected_candidate_head_must_match(sandbox):
    root, manifest, _, location = sandbox
    _write_contract(root.parent, manifest, pin_head="4" * 40)
    with pytest.raises(runtime.IdentityError, match="CANDIDATE_HEAD_MISMATCH"):
        with runtime.verified_runtime(location):
            pytest.fail("wrong head admitted")


def test_unreviewed_importable_file_blocks_identity(sandbox):
    root, _, _, location = sandbox
    _write(root / "python/deps/sitecustomize.py", b"raise SystemExit(42)")
    with pytest.raises(runtime.IdentityError, match="CANDIDATE_RUNTIME_INVENTORY_MISMATCH"):
        with runtime.verified_runtime(location):
            pytest.fail("extra import admitted")


def test_reparse_substitution_for_whole_runtime(sandbox):
    root, _, _, location = sandbox
    replacement = root.with_name("replacement")
    root.rename(replacement)
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(root), str(replacement)],
        check=False, capture_output=True,
    )
    assert result.returncode == 0
    try:
        with pytest.raises(runtime.IdentityError, match="TRUST_REPARSE_POINT"):
            with runtime.verified_runtime(location):
                pytest.fail("junction admitted")
    finally:
        root.rmdir()


def test_worktree_candidate_refuses_before_touching_policy_or_credentials(monkeypatch):
    def forbidden(*_, **__):
        pytest.fail("worktree is not a trusted runtime")

    monkeypatch.setattr(runner, "_verified_module", forbidden)
    monkeypatch.setattr(boundary, "read_provider_policy", forbidden)
    monkeypatch.setattr(key_store, "read_user_key", forbidden)
    with pytest.raises(runner.Refusal, match="CANDIDATE_EXECUTION_CONTEXT_UNTRUSTED"):
        runner.approval_preflight(review_record=b"", user_approval=b"", user_mac="")


def test_bootstrap_compiles_only_matching_checked_bytes(sandbox, monkeypatch):
    root, _, _, location = sandbox
    target = location.with_name("bootstrap.py")
    target.write_bytes(b"raise SystemExit(17)")
    with pytest.raises(runner.Refusal, match="CANDIDATE_FILE_HASH_MISMATCH"):
        runner._verified_module("unused_bootstrap", target, "0" * 64)


def _protect_synthetic(key):
    """Test-only encryption. The runtime never creates keys or ciphertext."""
    source = (c.c_ubyte * len(key)).from_buffer(key)
    entropy = c.create_string_buffer(key_store.ENTROPY, len(key_store.ENTROPY))
    source_blob, context_blob, protected = key_store._blob(source), key_store._blob(entropy), key_store._Blob()
    protect = boundary._api("crypt32", "CryptProtectData", w.BOOL, c.POINTER(key_store._Blob),
                            w.LPCWSTR, c.POINTER(key_store._Blob), w.LPVOID, w.LPVOID,
                            w.DWORD, c.POINTER(key_store._Blob))
    assert protect(c.byref(source_blob), None, c.byref(context_blob), None, None, 1, c.byref(protected))
    try:
        return c.string_at(protected.data, protected.size)
    finally:
        boundary._free(protected.data)


@pytest.fixture
def preflight(sandbox, monkeypatch):
    from contextlib import contextmanager
    from test_windows_boundary import protect_fixture

    root, _, digest, location = sandbox
    trust = root.parent
    state = trust.parent / "synthetic-state"
    state.mkdir()
    protect_fixture(state)
    run = state / runner.RUN_ID
    run.mkdir()
    journal = state / f"{runner.RUN_ID}.claim.jsonl"
    journal.touch()
    marker = run / "claim.jsonl"
    marker.write_bytes(replay._UNCLAIMED_MARKER)
    frozen = runner.load_frozen(root / "app")
    policy = runner.provider_policy_fields(frozen, HEAD)
    raw_policy = runner.canonical(policy)
    policy_digest = sha256(raw_policy).hexdigest()
    scope = {**policy, "policySha256": policy_digest, "candidateManifestSha256": digest}
    scope_sha = sha256(runner.canonical(scope)).hexdigest()
    sid = boundary.current_user_sid()
    review = runner.canonical({
        "decision": "APPROVE_TECHNICAL_SCOPE",
        "taskId": runner.TASK_ID, "runId": runner.RUN_ID,
        "candidateHead": HEAD, "scopeSha256": scope_sha, "policySha256": policy_digest,
        "requestSha256": list(frozen.digests),
        "approvalType": "CONVERSATION_AUDIT_RECORD", "cryptographicSignature": False,
    })
    receipt = {**scope, "role": "USER_APPROVAL", "decision": "AUTHORIZE_CANARY",
               "chatgptReviewSha256": sha256(review).hexdigest(), "expires": int(time.time()) + 90}
    key = bytearray(secrets.token_bytes(32))
    _write(trust / "provider-policy.json", raw_policy)
    _write(trust / "approval-authority-pins.json", runner.canonical({"USER": sha256(key).hexdigest()}))
    _write(state / "user-key.dpapi", _protect_synthetic(key))
    with (boundary.private_state_directory(state) as root_id,
          boundary.private_state_directory(run) as run_id,
          boundary.private_state_file(journal) as (_, journal_id),
          boundary.private_state_file(marker) as (_, marker_id)):
        enrollment = {
            "taskId": runner.TASK_ID, "runId": runner.RUN_ID, "scopeSha256": scope_sha,
            "host": replay._host_name(), "principalSid": sid, "boundary": replay.BOUNDARY, "version": 1,
            "stateRoot": replay._identity(root_id), "runDirectory": replay._identity(run_id),
            "journalFile": replay._identity(journal_id), "claimFile": replay._identity(marker_id),
        }
    header = runner.canonical(enrollment) + b"\n"
    _write(journal, header)
    _write(trust / "run-enrollment.json", runner.canonical({
        **enrollment, "candidateHead": HEAD, "candidateManifestSha256": digest, "policySha256": policy_digest,
    }))

    @contextmanager
    def verified():
        try:
            with runtime.verified_runtime(location) as identity:
                yield identity, boundary
        except runtime.IdentityError as error:
            raise runner.Refusal(str(error)) from None

    def forbidden(*_, **__):
        pytest.fail("preflight must not construct transport")

    monkeypatch.setattr(runner, "_verified_identity", verified)
    monkeypatch.setattr(runner, "_runtime_module", lambda _, name: {"replay_boundary": replay, "user_key_store": key_store}[name])
    monkeypatch.setattr(boundary, "current_state_root", lambda: state)
    monkeypatch.setattr(runner, "runtime", forbidden)
    monkeypatch.setattr(runner, "tracked_provider", forbidden)
    yield trust, state, journal, header, receipt, review, key
    key[:] = b"\0" * len(key)


def _admit(preflight, *, news=None, no_review=False, bad_mac=False, no_receipt=False):
    _, _, _, _, receipt, review, key = preflight
    raw = None if no_receipt else runner.canonical({**receipt, **(news or {})})
    mac = "0" * 64 if bad_mac else hmac.new(key, raw or b"", sha256).hexdigest()
    return runner.authorize(review_record=None if no_review else review, user_approval=raw, user_mac=mac)


def test_full_preflight_reads_native_dpapi_and_claims_once_without_network(preflight):
    trust, state, journal, header, *_ = preflight
    with key_store.read_user_key(state, boundary.current_user_sid()) as buffer:
        assert len(buffer) == 32 and any(buffer)
    assert not any(buffer)
    assert _admit(preflight) == {
        "status": "CLAIMED", "costUsd": "UNKNOWN_COST", "liveError": "LIVE_TRUST_REVIEW_PENDING",
    }
    assert json.loads(journal.read_bytes().removeprefix(header))["costUsd"] == "UNKNOWN_COST"
    with pytest.raises(runner.Refusal, match="CANARY_ALREADY_CLAIMED"):
        _admit(preflight)


@pytest.mark.parametrize("case, code", [
    ("missing-review", "CHATGPT_REVIEW_REQUIRED"), ("missing-approval", "USER_APPROVAL_INVALID"),
    ("bad-mac", "USER_APPROVAL_INVALID"), ("changed-pin", "USER_AUTHORITY_UNTRUSTED"),
    ("missing-pin", "TRUST_FILE_MISSING_OR_UNREADABLE"), ("bad-dpapi", "USER_KEY_UNAVAILABLE"),
    ("account-change", "USER_ACCOUNT_MISMATCH"), ("missing-policy", "TRUST_FILE_MISSING_OR_UNREADABLE"),
    ("wrong-policy", "PROVIDER_POLICY_INVALID"), ("wrong-image", "CANDIDATE_FILE_HASH_MISMATCH"),
    ("expired", "USER_APPROVAL_EXPIRED"), ("limit-change", "USER_APPROVAL_SCOPE_MISMATCH"),
    ("missing-anchor", "TRUST_FILE_MISSING_OR_UNREADABLE"),
])
def test_full_preflight_failures_do_not_consume_state(preflight, case, code, monkeypatch):
    trust, state, journal, header, receipt, review, _ = preflight
    options = {}
    if case == "missing-review":
        options["no_review"] = True
    elif case == "missing-approval":
        options["no_receipt"] = True
    elif case == "bad-mac":
        options["bad_mac"] = True
        monkeypatch.setattr(boundary, "load_authority_pins", lambda: pytest.fail("bad MAC must stop before pin"))
    elif case == "changed-pin":
        (trust / "approval-authority-pins.json").write_bytes(runner.canonical({"USER": "0" * 64}))
    elif case == "missing-pin":
        (trust / "approval-authority-pins.json").unlink()
    elif case == "bad-dpapi":
        (state / "user-key.dpapi").write_bytes(b"not a DPAPI blob")
    elif case == "account-change":
        path = trust / "run-enrollment.json"
        anchor = json.loads(path.read_bytes())
        _write(path, runner.canonical({**anchor, "principalSid": "S-1-5-21-321-321-321-1000"}))
        monkeypatch.setattr(key_store, "read_user_key", lambda *_: pytest.fail("wrong SID must stop before key"))
    elif case == "missing-policy":
        (trust / "provider-policy.json").unlink()
    elif case == "wrong-policy":
        (trust / "provider-policy.json").write_bytes(b"{}")
    elif case == "wrong-image":
        path = trust / "runtime" / runtime.RUNNER
        data = path.read_bytes()
        path.write_bytes(b"X" + data[1:])
        monkeypatch.setattr(key_store, "read_user_key", lambda *_: pytest.fail("identity must stop before key"))
    elif case == "expired":
        options["news"] = {"expires": 1}
    elif case == "limit-change":
        options["news"] = {"limits": {**receipt["limits"], "taskUsd": "1.00", "inputTokens": 12001}}
    elif case == "missing-anchor":
        (trust / "run-enrollment.json").unlink()
    with pytest.raises(runner.Refusal, match=f"^{code}$"):
        _admit(preflight, **options)
    assert journal.read_bytes() == header
