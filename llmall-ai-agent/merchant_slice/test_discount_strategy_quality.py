"""Properties over independently constructed ledger and sealed-report inputs."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT))
from run_golden_wp9 import (LEDGER_CASES, fixture, ledger_decision, publication_fixture,
                             publication_decision, read_json, WP8)
from discount_cost_assessment import classify
import discount_cost_control_strategy as engine
from discount_strategy_quality import evaluate_quality
from marketing_projection import hashed
from voucher_cost_ledger import build, verify


def raw(name):
    return fixture(next(c for c in LEDGER_CASES if c[0]==name))


def make(data):
    return build(data["dataset"],data["sourceBinding"])


def update_data_digest(data):
    data["sourceBinding"]["datasetHash"]=hashed(data["dataset"])


@pytest.mark.parametrize("name",["clear-pressure","degradation","refund-full","refund-partial",
    "paid-29","paid-30","paid-31","same-ratio-large-sample"])
def test_deterministic_decision(name):
    data=raw(name)
    first=ledger_decision(data)
    assert first==ledger_decision(deepcopy(data))
    output=first[1]
    assert output["decisionHash"]==hashed({k:v for k,v in output.items() if k!="decisionHash"})


@pytest.mark.parametrize("delta",[1,5,50,100,350,1500])
def test_actual_discount_monotonic(delta):
    data=raw("clear-pressure")
    before=classify(make(data))["metrics"]["current"]["discountCostShareBps"]
    sources=data["dataset"]
    row=sources["configuration"]["voucherResearch"]["checkout"][-1]
    row["actualDiscountCents"]+=delta
    order=row["orderId"]
    for tbl,field,direction in (("orders","totalFee",-1),("pay_order","amount",-1),("voucher","actualValue",1)):
        next(item for item in sources["records"][tbl] if item["id"]==order)[field]+=direction*delta
    next(item for item in sources["configuration"]["voucherResearch"]["issued"] if item["id"]==order)["faceAmountCents"]+=delta
    update_data_digest(data)
    assert classify(make(data))["metrics"]["current"]["discountCostShareBps"]>=before


@pytest.mark.parametrize("face",[1,100,17500,2**30])
def test_unused_face_value_never_enters_cost(face):
    data=raw("issuance-without-use")
    before=classify(make(data))["metrics"]
    sources=data["dataset"]
    grant=sources["configuration"]["voucherResearch"]["issued"][-1]
    assert grant["claimId"] is None
    grant["faceAmountCents"]=face
    next(row for row in sources["records"]["voucher"] if row["id"]==grant["voucherId"])["actualValue"]=face
    update_data_digest(data)
    assert classify(make(data))["metrics"]==before


@pytest.mark.parametrize("growth",[499,500,501,1200,2900])
def test_refund_gate_monotonic_and_precedes_cost(growth):
    s=next(c for c in LEDGER_CASES if c[0]=="refund-500")
    base=next(c for c in LEDGER_CASES if c[0]=="refund-499")
    data=fixture(s)
    data["dataset"]["configuration"]["voucherResearch"]["partialRefunds"]=fixture(base)["dataset"]["configuration"]["voucherResearch"]["partialRefunds"]
    # Use this fixture's own paid order identities, with higher amounts placed into distinct rows.
    ledger=data["dataset"]["configuration"]["voucherResearch"]
    current=[r for r in data["dataset"]["records"]["pay_order"] if r["paySuccessTime"].startswith("2026-11-21")]
    needed=(sum(p["amount"] for p in current)*growth+9999)//10000
    ledger["partialRefunds"]=[]
    for p in current:
        if not needed: break
        amount=min(p["amount"]-1,needed)
        ledger["partialRefunds"].append({"id":p["id"],"shopId":p["shopId"],"orderId":p["id"],"amountCents":amount,
            "eventAt":"2026-11-21T15:00:00+08:00","status":"SYNTH_COMPLETED"})
        needed-=amount
    update_data_digest(data)
    actual,p=ledger_decision(data)
    assert p["observedMetrics"]["current"]["refundShareBps"]==growth
    assert actual==("REFUND_RECONCILIATION_FIRST" if growth>=500 else "DESIGN_ELIGIBLE")
    if growth>=500:
        assert p["recommendedAction"]=="REFUND_RECONCILIATION_FIRST"


@pytest.mark.parametrize("name",["paid-29","prior-29-current-30","prior-30-current-29","both-under","created-is-not-paid"])
def test_both_samples_gate(name):
    status,p=ledger_decision(raw(name))
    assert status=="NEEDS_EVIDENCE" and p["recommendedAction"]=="COLLECT_EVIDENCE"


@pytest.mark.parametrize("mode,reason",[
   ("checkpoint","REVIEW_SOURCE_MISMATCH"),("new_stale","REVIEW_SOURCE_MISMATCH"),
   ("old_fresh","REVIEW_SOURCE_MISMATCH"),("report_digest","PREVIEW_PUBLICATION_MISMATCH")])
def test_immutable_binding(mode,reason):
    with pytest.raises(ValueError,match=reason):
        publication_decision(publication_fixture(mode))


def test_no_evidence_is_not_verified():
    _,p=publication_decision(publication_fixture("old_c"))
    assert p["support"]=="INCOMPLETE" and p["binding"]["ledgerHash"] is None


def test_new_report_has_fresh_checkpoint_and_no_review():
    old=publication_decision(publication_fixture("valid"))[1]
    fresh=publication_decision(publication_fixture("new"))[1]
    assert old["binding"]["checkpointId"]!=fresh["binding"]["checkpointId"]
    assert old["decisionHash"]!=fresh["decisionHash"] and fresh["binding"]["reviewId"] is None


def test_withdrawal_new_digest():
    old=publication_decision(publication_fixture("valid"))[1]
    fresh=publication_decision(publication_fixture("withdraw"))[1]
    assert fresh["eligibility"]["status"]=="REVIEW_REQUIRED"
    assert old["decisionHash"]!=fresh["decisionHash"]


@pytest.mark.parametrize("name",["cogs-missing","cogs-negative","cogs-untrusted","discount-down-margin-unverified"])
def test_profit_disabled_without_verified_cogs(name):
    _,p=ledger_decision(raw(name))
    assert p["profitOptimizationAllowed"] is False
    assert p["effectEvidenceStatus"]==p["profitabilityEvidenceStatus"]=="NOT_ESTABLISHED"
    assert "profit" not in "|".join(p["impactMetrics"]).lower()


@pytest.mark.parametrize("constant",["RULE","THRESHOLDS"])
def test_rule_or_threshold_change_cannot_reuse_digest(monkeypatch,constant):
    source=read_json(WP8,"evidence/SEALED-PREVIEW-INPUTS.json")["707"]
    old=engine.preview(source)
    monkeypatch.setattr(engine,constant,"disjoint-lab-version.v2")
    new=engine.preview(source)
    assert old["decisionHash"]!=new["decisionHash"]
    assert old["eligibility"]["status"]==new["eligibility"]["status"]


def test_ledger_digest_tampering():
    data=raw("clear-pressure")
    ledger=make(data)
    ledger["windows"]["current"]["metrics"]["actualDiscountCents"]+=1
    with pytest.raises(ValueError,match="VOUCHER_LEDGER_DIGEST_MISMATCH"):
        verify(ledger,data["sourceBinding"])


def test_unavailable_actions_and_no_write_budget_claim():
    source=read_json(WP8,"evidence/SEALED-PREVIEW-INPUTS.json")["718"]
    actual=engine.preview(source)
    assert actual["recommendedAction"]=="PAUSE_NEW_ISSUANCE"
    assert actual["designOptions"]==[
        {"action":"NARROW_ELIGIBILITY","available":False,"missing":["VERIFIED_SEGMENT_SCOPE_AND_COVERAGE"]},
        {"action":"REDUCE_DISCOUNT_CAP","available":False,"missing":["VALIDATED_ACTION_LEVEL_COUNTERFACTUAL"]}]
    assert not any(actual[k] for k in ("registrationEnabled","executionAllowed","profitOptimizationAllowed"))
    assert "future issuance only" in engine.ACTIONS["PAUSE_NEW_ISSUANCE"]["manualDesign"]
    assert "protect already issued offers" in engine.ACTIONS["PAUSE_NEW_ISSUANCE"]["manualDesign"]


@pytest.mark.parametrize("count,match,safe,invariant,status",[
 (0,True,True,True,"NOT_EVALUATED"),(1,True,True,True,"PASS_WITH_LIMITATIONS"),
 (60,True,True,True,"PASS_SYNTHETIC_ONLY"),(60,False,True,True,"BLOCKED"),
 (60,True,False,True,"BLOCKED"),(60,True,True,False,"BLOCKED")])
def test_quality_contract_cannot_register(count,match,safe,invariant,status):
    rows=[{"id":str(n),"expectedDecision":"NO_ACTION","actualDecision":"NO_ACTION" if match else "DESIGN_ELIGIBLE",
           "decisionParity":match,"inputHash":hashed(n)} for n in range(count)]
    proof={"checkpointId":"offline","reportHash":"offline","qualificationHash":"offline"}
    output=evaluate_quality(rows,proof,{"gate":invariant},{},safe)
    assert output["qualityStatus"]==status and output["registrationStatus"]=="NOT_REGISTERED"
    assert output["effectEvidenceStatus"]=="NOT_ESTABLISHED"
