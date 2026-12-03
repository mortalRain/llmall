from hashlib import sha256
import json
import os
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import pytest

from business_signals import CONTRACT, GUARD_CONTRACT, KEY, MINIMUM_PAID, eligibility, generate
from marketing_contract import decode, EXTENSION
from marketing_projection import build, hashed, make_capsule
from marketing_proposals import prepare

BASE = Path(__file__).resolve().parents[4]
ARCHIVE = Path(os.getenv("WP55_WP1_ARCHIVE", BASE/"AGENT-NEXT55-WP1/CHATGPT-REVIEW-PACKAGE.zip"))
FROZEN = Path(os.getenv("WP55_FROZEN", BASE/"AGENT-NEXT53-R1/a0-frozen-source"))
PIN = "a8959a5158837f0124c1f1ef7b075a9666024ca272f411f1bd1b7603e21ee738"
GROUPS = (("101","202","303"),("401","502","603"))
EXPECTED = {
    "101": ("PAYMENT_CONVERSION_DECLINE", "REVIEW_REQUIRED"),
    "202": ("OLD_CUSTOMER_REPEAT_DECLINE", "REVIEW_REQUIRED"),
    "303": ("EXCESSIVE_DISCOUNT_COST", "REVIEW_REQUIRED"),
    "401": ("TRAFFIC_UP_NET_RECEIPTS_DOWN", "REVIEW_REQUIRED"),
    "502": ("STABLE_OPERATIONS", "NO_PROPOSAL"),
    "603": ("INSUFFICIENT_EVIDENCE", "COLLECT_EVIDENCE"),
}


def test_contract_names_and_paid_gate():
    assert CONTRACT == "business-signal-contract.v1"
    assert GUARD_CONTRACT == "proposal-eligibility-contract.v1"
    assert MINIMUM_PAID == 30


def make(tmp, group, *, with_signals=True, edit=None):
    assert sha256(ARCHIVE.read_bytes()).hexdigest() == PIN
    with ZipFile(ARCHIVE) as old:
        raw = old.read(f"NEXT55-SYNTHETIC-DATASET/portfolio-{group+1}.json")
    ds = json.loads(raw)
    if edit:
        edit(ds)
        ds["meta"]["datasetHash"] = hashed({k:ds[k] for k in ("configuration","records")})
    file = tmp/"input.json"
    file.write_text(json.dumps(ds), encoding="utf8")
    report = dict(task_id=str(uuid4()), run_id=str(uuid4()), generation_id=str(uuid4()), fence=1,
                  start="2026-11-20", end="2026-11-27", shops=[dict(shop_id=sid) for sid in GROUPS[group]])
    pin = ds["meta"]["datasetHash"]
    ext = build(report, file, pin, FROZEN, tmp, "2026-11-27T12:00:00+08:00", with_signals=with_signals)
    return report, ext, pin, ds


def receipt(report, ext, pin):
    published = {**report, EXTENSION: ext}
    return published, {**{k:report[k] for k in ("task_id","run_id","generation_id","fence")},
                       "report_hash":hashed(published), "checkpoint_id":str(uuid4()), "dataset_hash":pin}


@pytest.fixture(scope="module",params=[0,1])
def projection_case(tmp_path_factory,request):
    return make(tmp_path_factory.mktemp("wp55"), request.param)


def test_original_six_store_bindings_and_guard(projection_case):
    report, ext, pin, _ = projection_case
    projection = decode(report, ext, pin)
    full, check = receipt(report, ext, pin)
    result = prepare(full, check, pin, FROZEN)
    assert result["budget"]["totalCandidateAllocationCents"] == 0
    for row in result["proposals"]:
        shop = row["shopId"]
        code, decision = EXPECTED[shop]
        guard = row["eligibilityGuard"]
        record = row["businessSignals"]
        assert code in [v["signalCode"] for v in record["signals"]]
        assert guard["eligible"] is False and guard["decision"] == decision
        assert row["snapshot"] is None and row["status"] != "WAITING_APPROVAL"
        for field,key in (("reportHash","report_hash"),("checkpointId","checkpoint_id"),
                          ("sourceTaskId","task_id"),("sourceRunId","run_id"),("generationId","generation_id"),
                          ("fence","fence"),("datasetHash","dataset_hash")):
            assert guard[field] == check[key]
        assert guard["signalPublicationHash"] == projection[KEY]["signalPublicationHash"]
        if shop=="101":
            assert record["comparisons"]["paymentConversionBps"] == [8571,5142]
        elif shop=="303":
            assert record["comparisons"]["paidDiscountExposureBps"] == [66,500]
        elif shop=="202":
            assert record["cohort"]["proof"]["knownOldCustomerCount"] == 15
            assert record["cohort"]["proof"]["windows"] == {
                "previous":{"activeOldCustomers":15,"repeatOldCustomers":15},
                "current":{"activeOldCustomers":3,"repeatOldCustomers":0}}
        elif shop=="401":
            matched = next(s for s in record["signals"] if s["signalCode"]==code)
            assert {(row["metrics"]["proofs"][ref]["metricId"], row["metrics"]["proofs"][ref]["period"])
                    for ref in matched["evidenceRefs"]} == {
                (metric, period) for metric in ("pv","netReceiptsCents","refundAmountCents","discountExposureCents")
                for period in ("previous","current")}
        elif shop=="603":
            assert row["metrics"]["periods"]["current"]["paidOrderCount"]["value"] == 29


@pytest.mark.parametrize("fault", ["replace", "cross-window", "cross-shop"])
def test_tamper_rejects_even_if_inner_hashes_recomputed(tmp_path,fault):
    report, ext, pin, _ = make(tmp_path,0)
    projection = decode(report, ext, pin)
    value = projection[KEY]
    first = value["stores"][0]
    signal = first["signals"][0]
    if fault=="replace":
        first["binding"]["taskId"] = str(uuid4())
    elif fault=="cross-window":
        signal["evidenceRefs"][0] = signal["evidenceRefs"][1]
    else:
        signal["evidenceRefs"][0] = value["stores"][1]["signals"][0]["evidenceRefs"][0]
    first["signalSetHash"] = hashed({k:v for k,v in first.items() if k!="signalSetHash"})
    value["signalPublicationHash"] = hashed({k:v for k,v in value.items() if k!="signalPublicationHash"})
    bad = {**ext,"projectionSha256":hashed(projection),"payload":make_capsule(projection)}
    with pytest.raises(ValueError,match="BUSINESS_SIGNAL_BINDING_MISMATCH"):
        decode(report,bad,pin)


def test_replacing_whole_published_signal_blocks_proposal(tmp_path):
    report, ext, pin, _ = make(tmp_path,0)
    full, check = receipt(report, ext, pin)
    contents = decode(report, ext, pin)
    contents.pop(KEY)
    full[EXTENSION] = {**ext,"projectionSha256":hashed(contents),"payload":make_capsule(contents)}
    with pytest.raises(ValueError,match="REPORT_NOT_BOUND_TO_VERIFIED_PUBLICATION"):
        prepare(full,check,pin,FROZEN)


def test_legacy_read_preserved_but_no_new_proposal(tmp_path):
    report, ext, pin, _ = make(tmp_path,0,with_signals=False)
    assert KEY not in decode(report,ext,pin)
    full, check = receipt(report,ext,pin)
    assert prepare(full,check,pin,FROZEN) == {"status":"LEGACY_SIGNAL_EXTENSION_UNAVAILABLE","proposals":[]}


def test_missing_identity_cannot_claim_old_customer_loss(tmp_path):
    report, ext, pin, ds = make(tmp_path,0)
    projection = decode(report,ext,pin)
    row = projection["stores"][1]
    ds["records"]["synthetic_user"]=[]
    result = generate(ds, projection["manifest"], row["shopId"], row["wp10Metrics"], row["diagnosis"])
    assert result["cohortStatus"]=="INSUFFICIENT_COHORT_EVIDENCE"
    assert all(v["signalCode"]!="OLD_CUSTOMER_REPEAT_DECLINE" for v in result["signals"])


def test_missing_source_coverage_fails_closed(tmp_path):
    def break_coverage(ds):
        ds["records"]["synthetic_source_coverage"][0]["missingDates"]=["2026-11-19"]
    report, ext, pin, _ = make(tmp_path,0,edit=break_coverage)
    projection = decode(report,ext,pin)
    assert all(eligibility(row)=="DATA_REPAIR" for row in projection[KEY]["stores"])
    full, check = receipt(report,ext,pin)
    assert prepare(full,check,pin,FROZEN) == {"status":"DATA_REPAIR","proposals":[]}

def test_multiple_signals_prioritize_discount_risk(tmp_path):
    def change_orders(ds):
        records = ds["records"]
        orders = [row for row in records["orders"] if row["shopId"] == 303 and row["createTime"][:10] >= "2026-11-20"]
        payments = {row["bizOrderNo"]: row for row in records["pay_order"] if row["shopId"] == 303}
        candidates = [row for row in orders if row["voucherId"] is None and row["status"] == 7]
        assert len(candidates) == 14
        for row in candidates:
            payments[row["id"]].update(status=1, paySuccessTime=None)
            row.update(status=1, payTime=None, verifyTime=None, closeTime=None, verifyCode=None)
    report, ext, pin, _ = make(tmp_path,0,edit=change_orders)
    full, check = receipt(report,ext,pin)
    plan=prepare(full,check,pin,FROZEN)
    row=plan["proposals"][2]
    codes=[v["signalCode"] for v in row["businessSignals"]["signals"]]
    assert codes[:2]==["EXCESSIVE_DISCOUNT_COST", "PAYMENT_CONVERSION_DECLINE"]
    assert row["businessAdvice"]["action"]=="DISCOUNT_COST_REVIEW"
    assert row["budget"]["candidateAllocationCents"]==0

def test_proposal_does_not_reopen_raw_calculation(tmp_path, monkeypatch):
    report, extension, pin, _ = make(tmp_path,0)
    final, check = receipt(report,extension,pin)

    def denied(*args, **kwargs):
        pytest.fail("First-run calculation invoked by proposal consumption")

    monkeypatch.setattr("business_signals.generate", denied)
    monkeypatch.setattr("business_signals._cohort", denied)
    monkeypatch.setattr("marketing_projection.build", denied)
    assert len(prepare(final,check,pin,FROZEN)["proposals"]) == 3
    check["dataset_hash"] = "0"*64
    with pytest.raises(ValueError,match="BUSINESS_SIGNAL_BINDING_MISMATCH"):
        prepare(final,check,pin,FROZEN)
