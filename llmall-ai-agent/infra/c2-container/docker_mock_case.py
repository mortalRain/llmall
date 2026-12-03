"""Run-owned synthetic fixtures and assertions for the isolated Compose topology."""
from contextlib import closing
from dataclasses import replace
from errno import ENETUNREACH, EHOSTUNREACH
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import stat
import sys
import time
from uuid import uuid4

# Seeding does not open business runtimes or import the test signer.
STATE = Path("/state")
TRUST = Path("/run/c2-trust")
SECRET = Path("/run/c2-secret/credential")
FIXTURES = Path("/fixtures")
PROFILE = "c7-synthetic-compose"
RID = "1c61c2d79007b6ba7972ddf6ffd3026a458768191620f411ab1594aba6921b80"
SUPPLIER = "cbd78cb7-178b-4857-9cdc-f27ec915b49a"


def seed():
    now = int(time.time())
    key = Path("/input/issuer.pub").read_bytes()
    assert len(key) == 32
    policy = {"class": "SYNTHETIC_TEST", "algorithm": "Ed25519",
              "issuer": "c3-independent-synthetic-approver", "sha256": sha256(key).hexdigest(),
              "notBefore": now - 30, "notAfter": now + 3600, "revoked": False}
    profile = {"class": "SYNTHETIC_TEST", "profileId": PROFILE, "provider": "DeepSeek",
               "model": "deepseek-flash", "endpoint": "https://api.deepseek.com/chat/completions",
               "uid": 65532, "gid": 65532, "notAfter": now + 3600}
    for name, value in (("trust", policy), ("trust-revoked", dict(policy, revoked=True)),
                        ("profile", profile), ("profile-mismatch", dict(profile, profileId="other-profile"))):
        path = TRUST / (name + ".json")
        path.write_text(json.dumps(value), encoding="utf8")
        path.chmod(0o444)
    for name, data in (("issuer.pub", key), ("wrong.pub", b"X" * 32)):
        path = TRUST / name
        path.write_bytes(data)
        path.chmod(0o444)
    SECRET.write_text("c3-synthetic-" + secrets.token_hex(16), encoding="ascii")
    SECRET.chmod(0o400)
    os.chown(SECRET, 65532, 65532)
    STATE.chmod(0o700)
    os.chown(STATE, 65532, 65532)
    return {"seeded": True, "syntheticSource": "GENERATED_IN_ISOLATED_LINUX_VOLUME"}


def audit_runtime():
    assert not Path("/var/run/docker.sock").exists()
    assert not any(k.startswith(("DEEPSEEK_", "OPENAI_", "AWS_", "VAULT_")) for k in os.environ)
    assert not Path("/state/.env").exists()
    assert os.statvfs("/").f_flag & os.ST_RDONLY
    assert [name for name in os.listdir("/sys/class/net")] == ["lo"]
    assert len(Path("/proc/net/route").read_text().splitlines()) == 1
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as canary:
        try:
            canary.connect(("192.0.2.1", 443))
        except OSError as error:
            assert error.errno in (ENETUNREACH, EHOSTUNREACH)
            blocked = error.errno
        else:
            raise AssertionError("ROUTE_CANARY_CONNECTED")
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    assert int(status["CapEff"].strip(), 16) == 0 and status["NoNewPrivs"].strip() == "1"
    limits = {name: (Path("/sys/fs/cgroup") / name).read_text().strip()
              for name in ("pids.max", "memory.max", "cpu.max")}
    assert limits == {"pids.max": "64", "memory.max": "268435456", "cpu.max": "100000 100000"}
    return {"uid": os.geteuid(), "gid": os.getegid(), "kernelRelease": os.uname().release,
            "architecture": os.uname().machine, "routeCanaryErrno": blocked, "interfaces": ["lo"],
            "limits": limits, "rootfsReadOnly": True, "dockerSocket": False,
            "credentialsMounted": SECRET.is_file()}


def synthetic_arguments(worker, edit=None):
    from merchant_slice.c2_authority import FIXED_AUTH_FIELDS
    from merchant_slice.c2_authority_test_fixtures import signed_receipt
    from merchant_slice.c2_mock_executor import bind_request
    from merchant_slice.marketing_replay_provider import canonical
    from merchant_slice.wire_contract_registry import C2, approval_hash, c2_draft, encode
    from merchant_slice.c2_linux_worker import SOURCES

    draft = c2_draft(SOURCES)
    packet = encode(C2, "SINGLE", SOURCES)
    assert packet.request_id == RID
    context = bind_request(draft["request"], packet.body, PROFILE)
    now = int(time.time())
    approval = {**context, **FIXED_AUTH_FIELDS, "authorizationId": str(uuid4()), "nonce": str(uuid4()),
                "expiry": now - 1 if edit == "expired" else now + 600}
    if edit == "new-request-id":
        approval["requestId"] = "1" * 64
    elif edit == "token-limit":
        approval["maxOutputTokens"] = 3073
    elif edit == "cost-limit":
        approval["maxCostCny"] = "0.10001"
    if edit == "legacy-auth":
        receipt = {"authorization": approval, "receipt": {"kind": "SYNTHETIC_LOOPBACK_APPROVAL"}}
    else:
        receipt = signed_receipt(approval)
    if edit == "bad-signature":
        receipt["signature"] = "0" * 128
    payload = {"receipt": receipt, "profile": PROFILE}
    pin = approval_hash(C2, payload, worker.directory / "wire.sqlite")
    reply = json.loads((FIXTURES / "c2-reply.json").read_bytes())
    reply["id"] = SUPPLIER
    if edit == "no-completion":
        del reply["id"]
    elif edit == "wrong-model":
        reply["model"] = "not-the-signed-model"
    return payload, pin, b"{" if edit == "bad-json" else canonical(reply)


def run_case(name):
    from merchant_slice.c2_linux_runtime import FileTrustAnchorProvider, FileCredentialProvider
    from merchant_slice.c2_linux_worker import DockerC2Worker, SOURCES
    from merchant_slice.c2_mock_executor import bind_request
    from merchant_slice.wire_contract_registry import C2, c2_draft, encode

    directory = STATE / name
    directory.mkdir(exist_ok=True, mode=0o700)
    worker = DockerC2Worker(directory)
    if name == "wrong-anchor":
        worker = replace(worker, anchor=FileTrustAnchorProvider(TRUST / "trust.json", TRUST / "wrong.pub"))
    if name == "revoked-anchor":
        worker = replace(worker, anchor=FileTrustAnchorProvider(TRUST / "trust-revoked.json", TRUST / "issuer.pub"))
    if name == "profile":
        worker = replace(worker, profile=TRUST / "profile-mismatch.json")
    payload, pin, response = synthetic_arguments(worker, name)
    if name == "read-replay":
        now = int(time.time())
        _, ledger = worker.open_session(now)
        draft = c2_draft(SOURCES)
        packet = encode(C2, "SINGLE", SOURCES)
        context = bind_request(draft["request"], packet.body, PROFILE)
        ledger.begin(payload["receipt"], context, packet.body, now=now)
        reader = FileCredentialProvider(ledger.verifier, worker.profile, SECRET, ledger.claim_credential)
        try:
            assert reader.read(payload["receipt"], context, packet.body, now=now).startswith("c3-synthetic-")
            try:
                reader.read(payload["receipt"], context, packet.body, now=now)
            except ValueError as error:
                assert str(error) == "C2_CREDENTIAL_ALREADY_CLAIMED_OR_FORBIDDEN"
            else:
                raise AssertionError("REPEATED_CREDENTIAL_READ_ACCEPTED")
        finally:
            ledger.close()
        state = ledger.recover()
        assert state["credentialReads"] == 1 and state["sendMarkers"] == 0
        return {"scenario": name, "status": "REJECTED_SECOND_READ", "ledger": state}
    expectations = {
        "wrong-anchor": "C2_TRUST_ANCHOR_NOT_ESTABLISHED",
        "revoked-anchor": "C2_TRUST_ANCHOR_NOT_ESTABLISHED",
        "expired": "C2_AUTHORIZATION_EXPIRED",
        "bad-signature": "C2_SIGNATURE_INVALID",
        "legacy-auth": "C2_RECEIPT_SHAPE_INVALID",
        "profile": "C2_CREDENTIAL_PROFILE_MISMATCH",
        "token-limit": "C2_AUTHORIZATION_CONTRACT",
        "cost-limit": "C2_AUTHORIZATION_CONTRACT",
        "bad-json": "C2_RESPONSE_JSON_INVALID",
        "no-completion": "C2_SUPPLIER_COMPLETION_ID_INVALID",
        "wrong-model": "C2_RESPONSE_MODEL_INVALID",
        "new-request-id": "C2_REQUEST_BINDING_MISMATCH",
    }
    try:
        result = worker.execute(payload, pin, response, fault=name if name in ("timeout", "hang") else "")
    except ValueError as error:
        if name not in expectations or str(error) != expectations[name]:
            raise
        result = {"scenario": name, "rejection": str(error)}
        if name not in ("wrong-anchor", "revoked-anchor"):
            _, ledger = worker.open_session(int(time.time()))
            snapshot = ledger.snapshot()
            sent = name in ("bad-json", "no-completion", "wrong-model")
            assert snapshot.get("sendMarkers", 0) == int(sent)
            assert snapshot.get("credentialReads", 0) == int(sent)
            if sent:
                assert snapshot["status"] == "UNKNOWN_DELIVERY" and snapshot["heldMicroCny"] == 40960
            result["ledger"] = snapshot
        return result
    if name in expectations:
        raise AssertionError("NEGATIVE_CASE_ACCEPTED")
    audit = result["ledger"]
    assert result["route"]["request_id"] == audit["requestId"] == RID
    assert audit["credentialReads"] == audit["sendMarkers"] == result["remote"]["sendAttempts"] == 1
    assert audit["reservedMicroCny"] == 40960
    if name == "timeout":
        assert audit["status"] == "UNKNOWN_DELIVERY" and audit["heldMicroCny"] == 40960
    elif name == "normal":
        assert audit["status"] == "SETTLED" and audit["heldMicroCny"] == 14640
        assert result["remote"]["localTokenEstimate"] == 5410
        assert audit["identity"]["supplierCompletionIdSha256"] == sha256(SUPPLIER.encode()).hexdigest()
        assert audit["identity"]["actualModel"] == "DeepSeek-V4.1-Flash-1017"
        assert audit["identity"]["usage"] == {"prompt_tokens": 5000, "completion_tokens": 580}
        assert audit["identity"]["finishReason"] == "stop"
        with closing(sqlite3.connect(directory / "wire-native.sqlite")) as db:
            assert db.execute("SELECT supplier_id FROM c2_response_identity").fetchone() == (SUPPLIER,)
    else:
        raise AssertionError("HUNG_WORKER_UNEXPECTEDLY_RETURNED")
    return {"scenario": name, "status": audit["status"], "route": result["route"], "ledger": audit}


def recover():
    from merchant_slice.c2_linux_worker import DockerC2Worker
    from merchant_slice.wire_contract_registry import C2, encode
    from merchant_slice.c2_linux_worker import SOURCES

    assert not SECRET.exists()
    worker = DockerC2Worker(STATE / "hang")
    session, ledger = worker.open_session(int(time.time()))
    before = ledger.snapshot()
    route = session.inspect(RID)
    result = worker.recover(RID)
    assert route["state"] == before["status"] == "REQUEST_SENT"
    assert result["route"]["state"] == result["nativeLedger"]["status"] == "UNKNOWN_DELIVERY"
    assert result["nativeLedger"]["heldMicroCny"] == 40960
    assert result["nativeLedger"]["sendMarkers"] == result["nativeLedger"]["credentialReads"] == 1
    assert result["route"]["request_id"] == result["nativeLedger"]["requestId"] == RID
    packet = encode(C2, "SINGLE", SOURCES)
    assert result["route"]["wire_hash"] == sha256(packet.body).hexdigest()
    assert result["route"]["version"] == C2
    rejected = []
    from merchant_slice.c2_mock_executor import bind_request
    from merchant_slice.wire_contract_registry import c2_draft
    context = bind_request(c2_draft(SOURCES)["request"], packet.body, PROFILE)
    for edit in (None, "new-request-id"):
        payload, _, _ = synthetic_arguments(worker, edit)
        try:
            ledger.begin(payload["receipt"], context, packet.body, now=int(time.time()))
        except ValueError as error:
            assert str(error) == ("C2_PILOT_ALREADY_CONSUMED" if edit is None else "C2_REQUEST_BINDING_MISMATCH")
            rejected.append(str(error))
        else:
            raise AssertionError("NATIVE_LEDGER_REARMED")
    try:
        session.start(RID)
    except ValueError as error:
        assert str(error) == "WIRE_AUTHORITY_ALREADY_CONSUMED"
        rejected.append(str(error))
    else:
        raise AssertionError("ROUTE_REARMED")
    assert ledger.snapshot() == result["nativeLedger"]
    return {"before": before, "after": result, "rejected": rejected,
            "recoveryHasCredentialMount": False, "runtime": audit_runtime()}


def verify_frozen_wires():
    from merchant_slice.c2_linux_worker import SOURCES
    from merchant_slice.wire_contract_registry import C2, CANDIDATE, LEGACY, encode, select

    return [{"version": version, "contractHash": select(version).digest,
             "wires": {slot: sha256(encode(version, slot, SOURCES).body).hexdigest()
                       for slot, *_ in select(version).requests}}
            for version in (LEGACY, CANDIDATE, C2)]


def main():
    mode = sys.argv[1]
    if mode == "seed":
        output = seed()
    elif mode == "probe":
        output = audit_runtime()
        assert output["uid"] == 65533 and not output["credentialsMounted"]
        try:
            SECRET.open("rb")
        except FileNotFoundError:
            pass
        else:
            raise AssertionError("OBSERVER_CREDENTIAL_VISIBLE")
    elif mode == "recover":
        output = recover()
    else:
        runtime = audit_runtime()
        assert runtime["uid"] == 65532 and runtime["credentialsMounted"]
        metadata = SECRET.stat()
        assert stat.S_IMODE(metadata.st_mode) == 0o400 and (metadata.st_uid, metadata.st_gid) == (65532, 65532)
        try:
            fd = os.open(SECRET, os.O_WRONLY)
        except OSError as error:
            assert error.errno in (13, 30)
        else:
            os.close(fd)
            raise AssertionError("CREDENTIAL_MOUNT_WRITABLE")
        runtime["secretFile"] = {"mode": "0400", "owner": metadata.st_uid, "group": metadata.st_gid,
                                 "readOnlyMount": bool(os.statvfs(SECRET).f_flag & os.ST_RDONLY)}
        cases = ("normal", "timeout", "wrong-anchor", "revoked-anchor", "expired", "bad-signature",
                 "legacy-auth", "profile", "read-replay", "token-limit", "cost-limit", "bad-json",
                 "no-completion", "wrong-model", "new-request-id")
        output = {"runtime": runtime, "scenarios": [run_case(name) for name in (cases if mode == "matrix" else (mode,))]}
        if mode == "matrix":
            output["frozenWires"] = verify_frozen_wires()
    print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
