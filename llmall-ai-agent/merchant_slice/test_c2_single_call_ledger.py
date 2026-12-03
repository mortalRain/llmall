"""C2 SQLite durability tests. Every candidate uses ephemeral signatures and no network."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import uuid

import pytest

if __package__:
    from .c2_authority import C2AuthorityVerifier, FIXED_AUTH_FIELDS
    from .c2_authority_test_fixtures import LAB_ISSUER, LAB_PUBLIC_KEY, signed_receipt
    from .c2_response_identity import TransportReceipt, decode_supplier_response
    from .c2_single_call_ledger import C2LedgerError, C2SingleCallLedger, check_cny_micro, RESERVED_CNY_MICRO
    from .marketing_replay_provider import canonical, fixture_envelope
else:
    from c2_authority import C2AuthorityVerifier, FIXED_AUTH_FIELDS
    from c2_authority_test_fixtures import LAB_ISSUER, LAB_PUBLIC_KEY, signed_receipt
    from c2_response_identity import TransportReceipt, decode_supplier_response
    from c2_single_call_ledger import C2LedgerError, C2SingleCallLedger, check_cny_micro, RESERVED_CNY_MICRO
    from marketing_replay_provider import canonical, fixture_envelope


ARCHIVE = Path("D:/codex/Chat/2026-11-11/referenced-chatgpt-conversation-this-is-an-2/outputs/"
               "AGENT-NEXT-21-WP17-R3-EVIDENCE.zip")
NOW = 2_000_000_000
MOCK_CREDENTIAL = "fixture-credential-for-ledger-tests"
SUPPLIER_ID = "50d83724-90c3-4670-b117-34f18a5d3d84"


def h(text):
    return sha256(text.encode()).hexdigest()


def fixture():
    wire = b"mock canonical c2 request; no network"
    stamp = uuid.uuid4().hex
    context = {
        "requestId": h(stamp), "taskId":str(uuid.uuid4()), "portfolioRunId":str(uuid.uuid4()),
        "provider":"DeepSeek","model":"deepseek-flash","endpoint":"https://api.deepseek.com/chat/completions",
        "inputHash":h("input"+stamp),"promptHash":h("prompt"+stamp),"datasetHash":h("dataset"),
        "reportHash":h("report"+stamp),"evidenceProjectionHash":h("projection"+stamp),
        "wireBodyHash":sha256(wire).hexdigest(),"promptVersion":"marketing-strategy-prompt.v1",
        "outputSchemaVersion":"marketing-strategy-output.v1","credentialProfileId":"c2-synthetic",
    }
    auth = {**context, **FIXED_AUTH_FIELDS, "authorizationId":str(uuid.uuid4()),
            "nonce":str(uuid.uuid4()), "expiry":NOW+60}
    return LAB_PUBLIC_KEY, signed_receipt(auth), context, wire


def start(ledger, sample):
    _, receipt, context, wire = sample
    return ledger.begin(receipt, context, wire, now=NOW)


def instance(path, sample):
    return C2SingleCallLedger(path,ARCHIVE,C2AuthorityVerifier(LAB_ISSUER,sample[0]))


def synthetic_response(binding, wire, prompt=122, completion=44):
    envelope = fixture_envelope({"stores":[]})
    envelope.update(id=SUPPLIER_ID,model="DeepSeek-V4.1-Flash-1017")
    envelope["usage"].update(prompt_tokens=prompt,completion_tokens=completion,
        total_tokens=prompt+completion,prompt_cache_miss_tokens=prompt)
    raw = canonical(envelope)
    typed = decode_supplier_response(raw,authorization=binding,
        transport=TransportReceipt.capture(binding,wire,raw,datetime.now(timezone.utc)),
        archive_path=ARCHIVE,credential=MOCK_CREDENTIAL)
    return typed, raw


def sql(path, script):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(script)


def test_integer_cny_boundary():
    assert check_cny_micro(100_000)==100_000
    assert RESERVED_CNY_MICRO==40_960
    for value in (100_001,-1,0.10,True):
        with pytest.raises(C2LedgerError,match="C2_BUDGET_EXCEEDED"):
            check_cny_micro(value)


def test_one_shot_use_and_actual_usage_bound(tmp_path):
    sample=fixture()
    ledger=instance(tmp_path/"winner.sqlite",sample)
    binding=start(ledger,sample)
    assert ledger.snapshot()["heldMicroCny"]==40_960
    with pytest.raises(C2LedgerError,match="C2_LEDGER_TRANSACTION_FAILED"):
        ledger.mark_sent(binding,now=NOW)
    assert ledger.claim_credential(binding,NOW)
    with pytest.raises(C2LedgerError,match="C2_CREDENTIAL_ALREADY"):
        ledger.claim_credential(binding,NOW)
    with pytest.raises(C2LedgerError,match="EXPIRED"):
        ledger.mark_sent(binding,now=NOW+60)
    ledger.mark_sent(binding,now=NOW)
    response,raw=synthetic_response(binding,sample[3],8192,3072)
    with pytest.raises(C2LedgerError,match="RESPONSE_BINDING"):
        ledger.receive(binding,response,raw+b" ")
    ledger.receive(binding,response,raw)
    with pytest.raises(C2LedgerError,match="INVALID_LEDGER_TRANSITION"):
        ledger.receive(binding,response,raw)
    result=ledger.settle(binding)
    assert result["status"]=="SETTLED" and result["heldMicroCny"]==40_960
    assert result["sendMarkers"]==1 and result["credentialReads"]==1
    assert result["identity"]["supplierCompletionIdSha256"]==h(SUPPLIER_ID)
    assert SUPPLIER_ID not in json.dumps(result)
    assert ledger.recover()==result
    with pytest.raises(C2LedgerError,match="PILOT_ALREADY_CONSUMED"):
        start(ledger,sample)


@pytest.mark.parametrize("same_scope",[True,False])
def test_concurrent_consumption_only_one_row(tmp_path,same_scope):
    path=tmp_path/"concurrent.sqlite"
    first=fixture()
    second=first if same_scope else fixture()
    barrier=threading.Barrier(2)
    outcomes=[]
    def contend(sample):
        ledger=instance(path,sample)
        barrier.wait(timeout=8)
        try:
            start(ledger,sample)
            outcomes.append("RESERVED")
        except C2LedgerError as error:
            outcomes.append(str(error))
        finally:
            ledger.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        for future in (pool.submit(contend,first),pool.submit(contend,second)):
            future.result(timeout=20)
    assert outcomes.count("RESERVED")==1
    assert set(outcomes)-{"RESERVED"} <= {"C2_PILOT_ACTIVE","C2_PILOT_ALREADY_CONSUMED"}
    assert instance(path,first).recover()["status"]=="CONFIRMED_NOT_SENT"


def permanent_lock_check(ledger,sample):
    with pytest.raises(C2LedgerError,match="PILOT_ALREADY_CONSUMED"):
        start(ledger,sample)
    other=fixture()
    with pytest.raises(C2LedgerError,match="PILOT_ALREADY_CONSUMED"):
        start(instance(ledger.path,other),other)


@pytest.mark.parametrize("phase,expected,held,sends",[
    ("AUTHORITY_AND_RESERVATION_COMMIT","CONFIRMED_NOT_SENT",0,0),
    ("CREDENTIAL_READ_COMMIT","CONFIRMED_NOT_SENT",0,0),
    ("REQUEST_SENT","UNKNOWN_DELIVERY",40_960,1),
    ("RESPONSE_RECEIVED","RESPONSE_RECEIVED",40_960,1),
])
def test_supervised_crash_and_independent_recovery(tmp_path,phase,expected,held,sends):
    sample=fixture()
    path=tmp_path/"crash.sqlite"
    fixture_path=tmp_path/"synthetic-authorization.json"
    fixture_path.write_bytes(canonical({"key":sample[0].hex(),"receipt":sample[1],
        "context":sample[2],"wire":sample[3].hex()}))
    env = {key:value for key,value in os.environ.items() if key.upper() in {"SYSTEMROOT","WINDIR","TEMP","TMP"}}
    env["PYTHONUTF8"] = "1"
    before=subprocess.run([sys.executable,"-B",str(Path(__file__)),str(path),str(fixture_path),phase],
                    env=env,capture_output=True,timeout=30,check=False)
    assert before.returncode==79,before.stderr.decode("utf8",errors="replace")
    ledger=instance(path,sample)
    recovered=ledger.recover()
    assert recovered["status"]==expected and recovered["heldMicroCny"]==held
    assert recovered["sendMarkers"]==sends and recovered["realModelRequests"]==0
    assert ledger.recover()==recovered
    permanent_lock_check(ledger,sample)


def test_reservation_fault_rolls_back_singleton_and_ledger_together(tmp_path):
    sample=fixture()
    path=tmp_path/"reserve.sqlite"
    ledger=instance(path,sample)
    assert ledger.snapshot()["status"]=="NO_RESERVATION"
    sql(path,"CREATE TRIGGER fault AFTER INSERT ON c2_consumption BEGIN SELECT RAISE(ABORT,'test'); END;")
    with pytest.raises(C2LedgerError,match="TRANSACTION_FAILED"):
        start(ledger,sample)
    assert ledger.snapshot()["status"]=="NO_RESERVATION"
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM c2_consumption").fetchone()==(0,)
    sql(path,"DROP TRIGGER fault;")
    start(ledger,sample)
    ledger.close()
    assert ledger.recover()["status"]=="CONFIRMED_NOT_SENT"


def test_commit_failure_rolls_back_both_rows(tmp_path):
    sample=fixture()
    path=tmp_path/"commit.sqlite"
    ledger=instance(path,sample)
    assert ledger.snapshot()["status"]=="NO_RESERVATION"
    sql(path,"""CREATE TABLE injected_parent (id INTEGER PRIMARY KEY);
        CREATE TABLE injected_child (id INTEGER REFERENCES injected_parent(id) DEFERRABLE INITIALLY DEFERRED);
        CREATE TRIGGER deferred_fault AFTER INSERT ON c2_consumption
        BEGIN INSERT INTO injected_child VALUES(1); END;""")
    with pytest.raises(C2LedgerError,match="TRANSACTION_FAILED"):
        start(ledger,sample)
    with closing(sqlite3.connect(path)) as db:
        for name in ("c2_consumption","net_calls","injected_child","net_events"):
            assert db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()==(0,)
    assert ledger.recover()["status"]=="NO_RESERVATION"


def test_settlement_failure_retains_hold_and_locks_run(tmp_path):
    sample=fixture()
    path=tmp_path/"settle.sqlite"
    ledger=instance(path,sample)
    binding=start(ledger,sample)
    ledger.claim_credential(binding,NOW)
    ledger.mark_sent(binding,now=NOW)
    response,raw=synthetic_response(binding,sample[3])
    ledger.receive(binding,response,raw)
    sql(path,"""CREATE TRIGGER settlement_fault BEFORE UPDATE OF state ON net_calls
        WHEN NEW.state='USAGE_RECONCILED' BEGIN SELECT RAISE(ABORT,'test'); END;""")
    with pytest.raises(C2LedgerError,match="TRANSACTION_FAILED"):
        ledger.settle(binding)
    recovered=ledger.recover()
    assert recovered["status"]=="RESPONSE_RECEIVED" and recovered["heldMicroCny"]==40_960
    assert recovered["sendMarkers"]==1
    permanent_lock_check(ledger,sample)


def test_no_recovery_while_supervisor_process_owns_guard(tmp_path):
    sample=fixture()
    path=tmp_path/"owner.sqlite"
    ledger=instance(path,sample)
    start(ledger,sample)
    with pytest.raises(C2LedgerError,match="PILOT_ACTIVE"):
        instance(path,sample).recover()
    ledger.close()
    assert instance(path,sample).recover()["status"]=="CONFIRMED_NOT_SENT"


def _crash_worker():
    path,fixture_path,phase=sys.argv[1:]
    data=json.loads(Path(fixture_path).read_bytes())
    sample=bytes.fromhex(data["key"]),data["receipt"],data["context"],bytes.fromhex(data["wire"])
    ledger=instance(path,sample)
    binding=start(ledger,sample)
    if phase!="AUTHORITY_AND_RESERVATION_COMMIT":
        ledger.claim_credential(binding,NOW)
    if phase in {"REQUEST_SENT","RESPONSE_RECEIVED"}:
        ledger.mark_sent(binding,now=NOW)
    if phase=="RESPONSE_RECEIVED":
        response,raw=synthetic_response(binding,sample[3])
        ledger.receive(binding,response,raw)
    os._exit(79)


if __name__=="__main__":
    _crash_worker()
