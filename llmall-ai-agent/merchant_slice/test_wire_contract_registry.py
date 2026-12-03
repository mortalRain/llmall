"""C6 uses original archive witnesses and deterministic synthetic approvals."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4
from zipfile import ZipFile

import pytest

from merchant_slice import wire_contract_registry as contracts
from merchant_slice.c2_authority import OfflineCredentialReader, SyntheticCredentialSource
from merchant_slice.c2_remote_provider import MockHttpPeer
from merchant_slice.c2_single_call_ledger import C2SingleCallLedger
from merchant_slice.marketing_replay_provider import canonical
from merchant_slice.test_c2_remote_provider import PROFILE, SECRET, TOKENIZER, sample
from merchant_slice.wire_contract_session import WireSession

ARCHIVES = Path("D:/codex/Chat/2026-11-11/referenced-chatgpt-conversation-this-is-an-2/outputs")
DELIVERY = Path(__file__).resolve().parents[3]
SOURCES = contracts.WireSources(
    ARCHIVES / "AGENT-NEXT-15-WP11-C1-LIVE-EVIDENCE.zip",
    ARCHIVES / "AGENT-NEXT-17-WP11-A-OUTPUT-OPTIMIZATION-EVIDENCE.zip",
    ARCHIVES / "AGENT-NEXT-21-WP17-R3-EVIDENCE.zip",
    DELIVERY / "C2/C2-OFFLINE-REQUEST.json",
)


def test_explicit_contract_versions():
    from merchant_slice.wire_contract_registry import LEGACY, CANDIDATE, C2, select

    assert select(LEGACY).reasoning_effort == "high"
    assert select(CANDIDATE).reasoning_effort == "low"
    assert select(C2).authorization_scope == "C2_SINGLE_CALL_V1"
    with pytest.raises(ValueError, match="^UNKNOWN_WIRE_CONTRACT$"):
        select("deepseek-flash")


def native(version, directory, now):
    contract = contracts.select(version)
    if version == contracts.LEGACY:
        with ZipFile(SOURCES.wp15) as source:
            plan = json.loads(source.read("config/wp15-live-authorization-draft.json"))
        plan.update(mode="LOOPBACK_TEST", authorizationState="USER_APPROVED",
                    endpoint="https://127.0.0.1:1/chat/completions",
                    approved=True, credentialReadAuthorized=True,
                    expiresAt=datetime.fromtimestamp(now + 300, timezone.utc).isoformat())
        proof = {"kind": "SYNTHETIC_LOOPBACK_APPROVAL", "authorizationDigest": sha256(canonical(plan)).hexdigest(),
                 "userMessageReference": "C6_SYNTHETIC_OFFLINE_ONLY"}
        return {"document": {"authorization": plan, "receipt": proof},
                "nativePin": sha256(canonical(proof)).hexdigest()}, None
    if version == contracts.CANDIDATE:
        return {"kind": contract.authorization_scope, "contractHash": contract.digest,
                "sequence": ["A", "B"], "execution": "MOCK_ONLY",
                "authorizationId": str(uuid4()), "expiry": now + 300}, None
    args, _ = sample(directory)
    return {"receipt": args["receipt"], "profile": PROFILE}, args["ledger"].verifier


def prepare(version, directory, *, slot=None, start=True):
    now = int(time.time())
    contract = contracts.select(version)
    packet = contracts.encode(version, slot or contract.requests[0][0], SOURCES)
    job = WireSession(directory / "wire.sqlite", SOURCES, version)
    payload, verifier = native(version, directory, now)
    pin = contracts.approval_hash(version, payload, job.path)
    if start:
        job.start(packet.request_id)
    return job, packet, payload, pin, verifier, now


@pytest.mark.parametrize(("version", "slot"), [
    (contracts.LEGACY, "A"), (contracts.LEGACY, "B"),
    (contracts.CANDIDATE, "A"), (contracts.CANDIDATE, "B"), (contracts.C2, "SINGLE"),
])
def test_original_wire_is_exact(version, slot):
    packet = contracts.encode(version, slot, SOURCES)
    if version == contracts.C2:
        expected = canonical(json.loads(SOURCES.c2_request.read_bytes())["wireBody"])
    else:
        archive = SOURCES.wp15 if version == contracts.LEGACY else SOURCES.wp17
        path = f"inputs/{slot}.wire.json" if version == contracts.LEGACY else f"evidence/{slot}.candidate-wire.json"
        with ZipFile(archive) as source:
            expected = source.read(path)
    assert packet.body == expected
    contract = contracts.select(version)
    assert sha256(expected).hexdigest() == contract.record()["wireBodyHash"][slot]
    document = json.loads(expected)
    assert document["model"] == "deepseek-flash"
    if version == contracts.C2:
        assert "reasoning_effort" not in document and document["thinking"] == {"type": "disabled"}
    else:
        prompt = document["messages"][0]["content"]
        assert document["reasoning_effort"] == contract.reasoning_effort
        assert sha256(prompt.encode()).hexdigest() == contract.prompt_hash
        assert sha256(prompt.rsplit(" Schema: ", 1)[1].encode()).hexdigest() == contract.schema_hash


@pytest.mark.parametrize("version", [contracts.LEGACY, contracts.CANDIDATE])
def test_original_order_native_pin_and_mock_session(tmp_path, version):
    job, packet, payload, pin, verifier, now = prepare(version, tmp_path)
    scope = job.contract.authorization_scope
    for slot in ("A", "B"):
        packet = contracts.encode(version, slot, SOURCES)
        job.check_authority(packet.request_id, scope, payload, pin, now=now)
        job.check_wire(packet.request_id, packet.body)
        job.reserve(packet.request_id)
        outcome = job.run_legacy_mock(packet.request_id, packet.body, scope, payload, pin, now=now)
        assert outcome["status"] == "SETTLED" and outcome["transport"] == "MOCK_TRANSPORT"
    events = job.events(packet.request_id)
    assert [r["request_id"] for r in events if r["state"] == "REQUEST_SENT"] == [
        row[1] for row in job.contract.requests]
    with pytest.raises(ValueError, match="WIRE_AUTHORITY_ALREADY_CONSUMED"):
        job.run_legacy_mock(packet.request_id, packet.body, scope, payload, pin, now=now)
    other = WireSession(tmp_path / "different.sqlite", SOURCES, version)
    other.start(job.contract.requests[0][1])
    with pytest.raises(ValueError, match="CROSS_CONTRACT_AUTHORITY_REJECTED"):
        other.check_authority(job.contract.requests[0][1], scope, payload, pin, now=now)


@pytest.mark.parametrize(("target", "donor"), [
    (a, b) for a in (contracts.LEGACY, contracts.CANDIDATE, contracts.C2)
    for b in (contracts.LEGACY, contracts.CANDIDATE, contracts.C2) if a != b
])
def test_all_cross_contract_receipts_rejected(tmp_path, target, donor):
    job, packet, _, _, _, now = prepare(target, tmp_path)
    payload, verifier = native(donor, tmp_path, now)
    donor_scope = contracts.select(donor).authorization_scope
    target_scope = job.contract.authorization_scope
    for scope, pin in ((donor_scope, contracts.approval_hash(donor, payload, job.path)),
                       (target_scope, contracts.approval_hash(donor, payload, job.path)),
                       (target_scope, contracts.approval_hash(target, payload, job.path))):
        with pytest.raises(ValueError):
            job.check_authority(packet.request_id, scope, payload, pin, now=now, c2_verifier=verifier)
    assert job.inspect(packet.request_id)["state"] == "SELECTED"


@pytest.mark.parametrize("change", ["prompt", "schema", "adapter", "wire", "model", "effort"])
def test_old_authority_rejected_after_contract_or_wire_change(tmp_path, change, monkeypatch):
    job, packet, payload, pin, _, now = prepare(contracts.LEGACY, tmp_path)
    scope = job.contract.authorization_scope
    if change in {"prompt", "schema", "adapter"}:
        field = {"prompt": "prompt_hash", "schema": "schema_hash", "adapter": "adapter_version"}[change]
        mutant = replace(job.contract, **{field: "f" * 64})
        monkeypatch.setattr(contracts, "_CONTRACTS", (mutant, contracts.select(contracts.CANDIDATE),
                                                    contracts.select(contracts.C2)))
        with pytest.raises(ValueError, match="CROSS_CONTRACT_AUTHORITY_REJECTED"):
            job.check_authority(packet.request_id, scope, payload, pin, now=now)
    else:
        job.check_authority(packet.request_id, scope, payload, pin, now=now)
        value = json.loads(packet.body)
        if change == "model":
            value["model"] = "unknown-model"
        elif change == "effort":
            value["reasoning_effort"] = "low"
        with pytest.raises(ValueError, match="FROZEN_WIRE_MISMATCH"):
            job.check_wire(packet.request_id, canonical(value) + (b" " if change == "wire" else b""))


@pytest.mark.parametrize("change", ["native-pin", "schema", "prompt", "expired"])
def test_original_approval_must_match_both_native_and_outer_gates(tmp_path, change):
    job, packet, payload, _, _, now = prepare(contracts.LEGACY, tmp_path)
    payload = deepcopy(payload)
    if change == "native-pin":
        payload["nativePin"] = "0" * 64
    else:
        doc = payload["document"]
        if change == "expired":
            doc["authorization"]["expiresAt"] = datetime.fromtimestamp(now - 1, timezone.utc).isoformat()
        else:
            doc["authorization"][change + "Hash"] = "0" * 64
        doc["receipt"]["authorizationDigest"] = sha256(canonical(doc["authorization"])).hexdigest()
        payload["nativePin"] = sha256(canonical(doc["receipt"])).hexdigest()
    with pytest.raises(ValueError, match="CROSS_CONTRACT_AUTHORITY_REJECTED"):
        job.check_authority(packet.request_id, job.contract.authorization_scope, payload,
                            contracts.approval_hash(job.contract.version, payload, job.path), now=now)


def test_unknown_version_unregistered_slot_order_and_cross_ledger(tmp_path):
    job, packet, payload, pin, _, now = prepare(contracts.LEGACY, tmp_path)
    other = WireSession(job.path, SOURCES, contracts.CANDIDATE)
    with pytest.raises(ValueError, match="CROSS_CONTRACT_LEDGER_REJECTED"):
        other.recover(packet.request_id)
    with pytest.raises(ValueError, match="UNKNOWN_WIRE_CONTRACT"):
        WireSession(job.path, SOURCES, "next22-unknown.v1")
    with pytest.raises(ValueError, match="WIRE_REQUEST_SEQUENCE_REJECTED"):
        contracts.encode(job.contract.version, "C", SOURCES)
    b = contracts.encode(job.contract.version, "B", SOURCES)
    with pytest.raises(ValueError, match="WIRE_REQUEST_SEQUENCE_REJECTED"):
        job.start(b.request_id)
    with pytest.raises(ValueError, match="WIRE_REQUEST_SEQUENCE_REJECTED"):
        job.check_authority(b.request_id, job.contract.authorization_scope, payload, pin, now=now)


@pytest.mark.parametrize("fault", ["", "timeout"])
def test_c2_through_registry_and_native_remote_mock(tmp_path, fault):
    job, packet, payload, pin, verifier, now = prepare(contracts.C2, tmp_path)
    _, reply = sample(tmp_path)
    ledger = C2SingleCallLedger(tmp_path / "wire-native.sqlite", SOURCES.wp21, verifier)
    reader = OfflineCredentialReader(verifier, SyntheticCredentialSource(PROFILE, SECRET), ledger.claim_credential)
    peer = MockHttpPeer(canonical(reply), fault)
    job.check_authority(packet.request_id, job.contract.authorization_scope, payload, pin,
                        now=now, c2_verifier=verifier)
    job.check_wire(packet.request_id, packet.body)
    job.reserve(packet.request_id)
    result = job.run_c2_mock(packet.request_id, packet.body, payload, pin, now=now,
                             ledger=ledger, credential_reader=reader, transport=peer, tokenizer_runtime=TOKENIZER)
    state = "UNKNOWN_DELIVERY" if fault else "SETTLED"
    assert result["status"] == job.inspect(packet.request_id)["state"] == ledger.snapshot()["status"] == state
    assert ledger.snapshot()["credentialReads"] == ledger.snapshot()["sendMarkers"] == peer.exchanges == 1
    assert ledger.snapshot()["heldMicroCny"] == (40960 if fault else 14640)
    assert job.recover(packet.request_id)["request_id"] == packet.request_id
    with pytest.raises(ValueError, match="WIRE_AUTHORITY_ALREADY_CONSUMED"):
        job.run_c2_mock(packet.request_id, packet.body, payload, pin, now=now,
                        ledger=ledger, credential_reader=reader, transport=MockHttpPeer(canonical(reply)),
                        tokenizer_runtime=TOKENIZER)


def test_foreign_sqlite_namespace_rejected(tmp_path):
    path = tmp_path / "foreign.sqlite"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE net_calls(id INTEGER)")
    job = WireSession(path, SOURCES, contracts.C2)
    with pytest.raises(ValueError, match="CROSS_CONTRACT_LEDGER_REJECTED"):
        job.start(job.contract.requests[0][1])


def test_candidate_expiry_and_different_approval_cannot_continue_b(tmp_path):
    job, packet, payload, pin, _, now = prepare(contracts.CANDIDATE, tmp_path)
    scope = job.contract.authorization_scope
    with pytest.raises(ValueError, match="CROSS_CONTRACT_AUTHORITY_REJECTED"):
        job.check_authority(packet.request_id, scope, payload, pin, now=now + 301)
    job.check_authority(packet.request_id, scope, payload, pin, now=now)
    job.check_wire(packet.request_id, packet.body)
    job.reserve(packet.request_id)
    job.run_legacy_mock(packet.request_id, packet.body, scope, payload, pin, now=now)
    second = job.contract.requests[1][1]
    another, _ = native(contracts.CANDIDATE, tmp_path, now)
    with pytest.raises(ValueError, match="CROSS_CONTRACT_AUTHORITY_REJECTED"):
        job.check_authority(second, scope, another, contracts.approval_hash(
            job.contract.version, another, job.path), now=now)


def test_c2_recovery_uses_native_settlement_if_outer_job_was_interrupted(tmp_path, monkeypatch):
    from merchant_slice import wire_contract_session

    job, packet, payload, pin, verifier, now = prepare(contracts.C2, tmp_path)
    _, reply = sample(tmp_path)
    ledger = C2SingleCallLedger(tmp_path / "wire-native.sqlite", SOURCES.wp21, verifier)
    reader = OfflineCredentialReader(verifier, SyntheticCredentialSource(PROFILE, SECRET), ledger.claim_credential)
    job.check_authority(packet.request_id, job.contract.authorization_scope, payload, pin,
                        now=now, c2_verifier=verifier)
    job.check_wire(packet.request_id, packet.body)
    job.reserve(packet.request_id)
    def interrupted(*args):
        raise RuntimeError("outer-owner-interrupted")
    with monkeypatch.context() as context:
        context.setattr(wire_contract_session.WireSession, "_settle", interrupted)
        with pytest.raises(RuntimeError, match="outer-owner-interrupted"):
            job.run_c2_mock(packet.request_id, packet.body, payload, pin, now=now, ledger=ledger,
                            credential_reader=reader, transport=MockHttpPeer(canonical(reply)),
                            tokenizer_runtime=TOKENIZER)
    assert job.inspect(packet.request_id)["state"] == "REQUEST_SENT"
    recovered = job.recover_c2(packet.request_id, ledger)
    assert recovered["route"]["state"] == recovered["nativeLedger"]["status"] == "SETTLED"
    assert recovered["nativeLedger"]["heldMicroCny"] == 14640
