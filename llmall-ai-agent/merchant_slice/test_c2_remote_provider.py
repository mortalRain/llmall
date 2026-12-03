"""C4 integration tests use only sealed synthetic inputs and responses."""
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

import pytest

from merchant_slice.c2_authority import (
    C2AuthorityVerifier, FIXED_AUTH_FIELDS, OfflineCredentialReader, SyntheticCredentialSource,
)
from merchant_slice.c2_authority_test_fixtures import LAB_ISSUER, LAB_PUBLIC_KEY, signed_receipt
from merchant_slice.c2_mock_executor import bind_request
from merchant_slice.c2_single_call_ledger import C2SingleCallLedger
from merchant_slice.marketing_replay_provider import canonical

DELIVERY = Path(__file__).resolve().parents[3]
NEXT21 = Path("D:/codex/Chat/2026-11-11/referenced-chatgpt-conversation-this-is-an-2")
ARCHIVE = NEXT21 / "outputs/AGENT-NEXT-21-WP17-R3-EVIDENCE.zip"
TOKENIZER = NEXT21 / "work/wp21-response-trust/source/.runtime-libs"
COMPLETION_ID = "de7acdd3-2bd8-43a2-a8bf-f9b84acbe973"
PROFILE = "c4-synthetic-profile"
SECRET = "c3-synthetic-c4a001f00d"
MODE = "C2_SINGLE_CALL_V1"


def sample(directory, *, public_key=LAB_PUBLIC_KEY):
    draft = json.loads((DELIVERY / "C2/C2-OFFLINE-REQUEST.json").read_bytes())
    c1 = json.loads((DELIVERY / "C1/C1-PRODUCT-INPUT.json").read_bytes())
    reply = deepcopy(c1["sealedFixture"]["responses"][draft["inputHash"]])
    reply.update(id=COMPLETION_ID, model="DeepSeek-V4.1-Flash-1017")
    reply["usage"].update(prompt_tokens=5000, completion_tokens=580, total_tokens=5580,
                          prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=5000)
    wire = canonical(draft["wireBody"])
    context = bind_request(draft["request"], wire, PROFILE)
    grant = {**context, **FIXED_AUTH_FIELDS, "authorizationId": str(uuid4()),
             "nonce": str(uuid4()), "expiry": int(time.time()) + 180}
    verifier = C2AuthorityVerifier(LAB_ISSUER, public_key)
    ledger = C2SingleCallLedger(directory / "c4.sqlite", ARCHIVE, verifier)
    reader = OfflineCredentialReader(verifier, SyntheticCredentialSource(PROFILE, SECRET),
                                     ledger.claim_credential)
    return dict(mode=MODE, receipt=signed_receipt(grant), request=draft["request"], wire=wire,
                credential_profile_id=PROFILE, ledger=ledger, credential_reader=reader,
                archive=ARCHIVE, tokenizer_runtime=TOKENIZER), reply


def test_c2_settles_through_remote_provider_and_http_framing(tmp_path):
    from merchant_slice import c2_remote_provider as remote
    args, reply = sample(tmp_path)
    result = remote.run_remote_mock(**args, transport=remote.MockHttpPeer(canonical(reply)))
    audit = args["ledger"].snapshot()
    assert result["status"] == "SETTLED" and result["sendAttempts"] == 1
    assert result["transport"] == "MOCK_TRANSPORT" and result["realModelRequests"] == 0
    assert audit["sendMarkers"] == audit["credentialReads"] == 1
    assert audit["reservedMicroCny"] == 40960 and audit["heldMicroCny"] == 14640
    identity = audit["identity"]
    assert identity == result["supplier"]
    assert identity["actualModel"] == reply["model"]
    assert identity["requestId"] == args["receipt"]["authorization"]["requestId"]
    assert identity["authorizationId"] == args["receipt"]["authorization"]["authorizationId"]
    assert identity["wireBodyHash"] == sha256(args["wire"]).hexdigest()
    assert identity["responseBodyHash"] == sha256(canonical(reply)).hexdigest()
    assert identity["supplierCompletionIdSha256"] == sha256(COMPLETION_ID.encode()).hexdigest()
    assert identity["usage"] == {"prompt_tokens": 5000, "completion_tokens": 580}
    assert identity["finishReason"] == "stop"
    assert all(outcome["status"] == "MODEL_REPLAYED" for outcome in result["businessOutcomes"].values())
    with closing(sqlite3.connect(args["ledger"].path)) as db:
        assert db.execute("SELECT supplier_id FROM c2_response_identity").fetchone() == (COMPLETION_ID,)
    assert COMPLETION_ID not in json.dumps(result) and SECRET not in json.dumps(result)


@pytest.mark.parametrize(("edit", "error"), [
    ("legacy-receipt", "C2_RECEIPT_SHAPE_INVALID"),
    ("wrong-mode", "C2_REMOTE_MODE_REQUIRED"),
    ("untrusted-issuer", "C2_ISSUER_UNTRUSTED"),
    ("wrong-key", "C2_SIGNATURE_INVALID"),
    ("request-id", "C2_REQUEST_BINDING_MISMATCH"),
    ("wire-hash", "C2_REQUEST_BINDING_MISMATCH"),
    ("wire-bytes", "C2_WIRE_PROTOCOL_MISMATCH"),
    ("model", "C2_AUTHORIZATION_CONTRACT"),
    ("endpoint", "C2_AUTHORIZATION_CONTRACT"),
    ("tokens", "C2_AUTHORIZATION_CONTRACT"),
    ("budget", "C2_AUTHORIZATION_CONTRACT"),
    ("credential-profile", "C2_CREDENTIAL_PROFILE_MISMATCH"),
    ("unbound-reader", "C2_CREDENTIAL_GATE_NOT_BOUND"),
])
def test_invalid_admission_never_hits_http_peer(tmp_path, edit, error):
    from merchant_slice import c2_remote_provider as remote
    args, reply = sample(tmp_path, public_key=bytes(range(32)) if edit == "wrong-key" else LAB_PUBLIC_KEY)
    grant = dict(args["receipt"]["authorization"])
    if edit == "legacy-receipt":
        args["receipt"] = {"authorization": grant, "receipt": {"kind": "SYNTHETIC_LOOPBACK_APPROVAL"}}
    elif edit == "wrong-mode":
        args["mode"] = "LIVE_AB_ONESHOT"
    elif edit == "untrusted-issuer":
        args["receipt"] = signed_receipt(grant, issuer="unknown-approver")
    elif edit == "wire-bytes":
        args["wire"] += b" "
    elif edit in ("credential-profile", "unbound-reader"):
        ledger = args["ledger"]
        source = SyntheticCredentialSource("different-profile" if edit == "credential-profile" else PROFILE,
                                           SECRET)
        claim = ledger.claim_credential if edit == "credential-profile" else lambda *unused: True
        args["credential_reader"] = OfflineCredentialReader(ledger.verifier, source, claim)
    elif edit != "wrong-key":
        key, value = {
            "request-id": ("requestId", "2" * 64),
            "wire-hash": ("wireBodyHash", "3" * 64),
            "model": ("model", "not-deepseek"),
            "endpoint": ("endpoint", "https://example.invalid/chat/completions"),
            "tokens": ("maxOutputTokens", 3073),
            "budget": ("maxCostCny", "0.100001"),
        }[edit]
        args["receipt"] = signed_receipt({**grant, key: value})
    peer = remote.MockHttpPeer(canonical(reply))
    with pytest.raises(ValueError, match=f"^{error}$"):
        remote.run_remote_mock(**args, transport=peer)
    assert peer.exchanges == 0
    state = args["ledger"].snapshot()
    if edit == "credential-profile":
        assert state["status"] == "CONFIRMED_NOT_SENT" and state["credentialReads"] == 0
    else:
        assert state["status"] == "NO_RESERVATION"


@pytest.mark.parametrize("fault", ["", "timeout"])
def test_consumed_grant_cannot_read_or_send_again(tmp_path, fault):
    from merchant_slice import c2_remote_provider as remote
    args, reply = sample(tmp_path)
    peer = remote.MockHttpPeer(canonical(reply), fault)
    result = remote.run_remote_mock(**args, transport=peer)
    expected = "UNKNOWN_DELIVERY" if fault else "SETTLED"
    assert peer.exchanges == 1 and result["status"] == expected
    before = args["ledger"].snapshot()
    if fault:
        assert before["heldMicroCny"] == 40960 and before["identity"] is None
    second = remote.MockHttpPeer(canonical(reply))
    with pytest.raises(ValueError, match="C2_PILOT_ALREADY_CONSUMED"):
        remote.run_remote_mock(**args, transport=second)
    with pytest.raises(ValueError, match="C2_ACTIVE_BINDING_MISMATCH"):
        args["credential_reader"].read(args["receipt"], bind_request(
            args["request"], args["wire"], PROFILE), args["wire"], now=int(time.time()))
    assert second.exchanges == 0 and args["ledger"].recover() == before


@pytest.mark.parametrize(("edit", "code"), [
    ("missing-id", "C2_SUPPLIER_COMPLETION_ID_INVALID"),
    ("bad-model", "C2_RESPONSE_MODEL_INVALID"),
    ("missing-usage", "C2_RESPONSE_USAGE_UNKNOWN"),
    ("length", "C2_RESPONSE_FINISH_LENGTH"),
    ("bad-json", "C2_RESPONSE_JSON_INVALID"),
    ("usage-over-cap", "C2_RESPONSE_TOKEN_LIMIT"),
    ("wrong-response-hash", "C2_RESPONSE_BINDING_MISMATCH"),
    ("wrong-request-binding", "C2_RESPONSE_BINDING_MISMATCH"),
])
def test_invalid_response_never_settles_or_emits_proposal(tmp_path, monkeypatch, edit, code):
    from dataclasses import replace

    from merchant_slice import c2_remote_provider as remote
    args, reply = sample(tmp_path)
    if edit == "missing-id":
        del reply["id"]
    elif edit == "bad-model":
        reply["model"] = "model-outside-signed-profile"
    elif edit == "missing-usage":
        del reply["usage"]
    elif edit == "length":
        reply["choices"][0]["finish_reason"] = "length"
    elif edit == "usage-over-cap":
        reply["usage"].update(prompt_tokens=8193, total_tokens=8773, prompt_cache_miss_tokens=8193)
    elif edit in {"wrong-response-hash", "wrong-request-binding"}:
        original = remote.TransportReceipt.capture
        field = "response_body_hash" if edit == "wrong-response-hash" else "request_id"
        monkeypatch.setattr(remote.TransportReceipt, "capture",
                            lambda *values: replace(original(*values), **{field: "a" * 64}))
    peer = remote.MockHttpPeer(b"{" if edit == "bad-json" else canonical(reply))
    with pytest.raises(ValueError, match=f"^{code}$"):
        remote.run_remote_mock(**args, transport=peer)
    audit = args["ledger"].snapshot()
    assert peer.exchanges == 1 and audit["status"] == "UNKNOWN_DELIVERY"
    assert audit["identity"] is None and audit["heldMicroCny"] == 40960


def test_production_and_legacy_http_do_not_accept_c2_receipt(tmp_path, monkeypatch):
    from types import ModuleType
    import sys
    from zipfile import ZipFile

    from merchant_slice import c2_remote_provider as remote
    args, _ = sample(tmp_path)
    endpoint = args["receipt"]["authorization"]["endpoint"]
    with remote.reviewed_remote(ARCHIVE) as sealed, ZipFile(ARCHIVE) as source:
        authority = ModuleType("live_authority")
        exec(compile(source.read("source/live_authority.py"), "live_authority.py", "exec"), authority.__dict__)
        monkeypatch.setitem(sys.modules, "live_authority", authority)
        transport = sealed.HttpTransport()
        calls = []
        monkeypatch.setattr(transport, "_connect", lambda *values: calls.append("connect"))
        for mode, code in ((MODE, "REAL_MODEL_CALLS_DISABLED"),
                           ("LIVE_AB_ONESHOT", "LIVE_AB_AUTHORIZATION_REQUIRED")):
            config = sealed.NetworkConfig(endpoint, mode=mode, endpoint_path="/chat/completions",
                                         allowed_endpoints=(endpoint,), remote_enabled=True,
                                         real_model_calls_enabled=True, timeout_seconds=180,
                                         timeouts=sealed.TimeoutPolicy(), authorization=args["receipt"])
            with pytest.raises(sealed.Denied, match=f"^{code}$"):
                transport.send(config, args["wire"], SECRET, lambda: calls.append("sent"))
        with pytest.raises(sealed.Denied, match="APPROVAL"):
            authority.verify_receipt(args["receipt"], authority.ApprovalPin("x", "ACTUAL_USER_APPROVAL"),
                                     "LIVE_AB_ONESHOT")
        assert not calls


def test_callback_equality_does_not_establish_ledger_binding(tmp_path):
    from merchant_slice import c2_remote_provider as remote

    class UntrustedClaim:
        def __eq__(self, other):
            return True

        def __call__(self, *unused):
            pytest.fail("Untrusted credential claim was executed")

    args, reply = sample(tmp_path)
    ledger = args["ledger"]
    args["credential_reader"] = OfflineCredentialReader(
        ledger.verifier, SyntheticCredentialSource(PROFILE, SECRET), UntrustedClaim())
    with pytest.raises(remote.RemoteMockError, match="C2_CREDENTIAL_GATE_NOT_BOUND"):
        remote.run_remote_mock(**args, transport=remote.MockHttpPeer(canonical(reply)))
    assert ledger.snapshot()["status"] == "NO_RESERVATION"
