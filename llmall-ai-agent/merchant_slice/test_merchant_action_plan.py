from uuid import uuid4

import pytest
from marketing_contract import decode
from marketing_projection import hashed
from merchant_action_plan import build
from test_strategy_fit_preview import records
from test_wp55_business_signals import make, receipt as bind


def confirmed(row):
    return dict(row,reviewVersion=row["reviewVersion"]+1,reviewAction="CONFIRM_ISSUE",reviewId=str(uuid4()))


def make_review(final, receipt, extension, sid):
    projection=decode({k:v for k,v in final.items() if k!="marketingEvidence"},extension,receipt["dataset_hash"])
    signal=next(v for v in projection["businessSignals"]["stores"] if v["binding"]["shopId"]==sid)
    item=signal["signals"][0]
    return {"taskId":final["task_id"],"shopId":sid,"reportHash":receipt["report_hash"],
      "checkpointId":receipt["checkpoint_id"],"signalHash":signal["signalSetHash"],"signalCode":item["signalCode"],
      "evidenceRefs":item["evidenceRefs"],"reviewerId":"7001","reviewVersion":1,"reviewAction":"CONFIRM_ISSUE",
      "reviewId":str(uuid4()),"signalContractVersion":"business-signal-contract.v1"}


@pytest.mark.parametrize("group,outcomes",[(1,["DISPUTE_RECONCILIATION","COHORT_EVIDENCE_COLLECTION","DEFERRED_ACTION"]),
    (2,["REVENUE_RECONCILIATION_PLAN","NO_ACTION","DATA_COLLECTION_PLAN"])])
def test_original_six_stores(group,outcomes):
    report,proof,audit=records(group)
    observed=[]
    for shop,rows in audit.items():
        item=build(report,proof,shop,list(reversed(rows)))["outcomes"][0]
        observed.append(item["actionType"])
        plan=item["plan"]
        if shop=="502":
            assert plan is None
            continue
        assert plan["reportHash"]==proof["report_hash"] and plan["checkpointId"]==proof["checkpoint_id"]
        assert plan["budgetImpact"]=="ZERO_SPEND" and plan["executionMode"]=="MANUAL_REVIEW_ONLY"
        assert plan["planHash"]==hashed({k:v for k,v in plan.items() if k!="planHash"})
        if shop=="603":
            assert plan["sampleGate"]["currentPaid"]==29 and plan["sampleGate"]["minimumPerWindow"]==30
        if shop=="401":
            assert {v["metric"] for v in plan["observations"]}=={
                "pv","refundAmountCents","discountExposureCents","netReceiptsCents","paidOrderCount","averagePaidOrderValue"}
    assert observed==outcomes


@pytest.mark.parametrize("shop,outcome",[("101","PAYMENT_FUNNEL_INVESTIGATION"),("202","COHORT_EVIDENCE_COLLECTION"),
    ("303","DISCOUNT_EXPOSURE_AUDIT")])
def test_confirmed_clones_have_new_ids_and_original_history(shop,outcome):
    report,proof,audit=records(1)
    original=build(report,proof,shop,audit[shop])["outcomes"][0]["plan"]
    newer=confirmed(audit[shop][-1])
    body=build(report,proof,shop,[newer,*audit[shop]])
    plan=body["outcomes"][0]["plan"]
    assert plan["actionType"]==outcome and plan["planId"]!=original["planId"]
    assert build(report,proof,shop,[*audit[shop],newer])==body
    historic=build(report,proof,shop,[audit[shop][-1]],history_signal=newer["signalCode"])
    assert historic["outcomes"][0]["plan"]==original and historic["view"]=="HISTORICAL_REVIEW"


def test_mismatched_publication_or_signal_fails_closed():
    report,proof,audit=records(1)
    for field in ("checkpointId","reportHash","signalHash","shopId"):
        with pytest.raises(ValueError,match="REVIEW_SOURCE_MISMATCH"):
            build(report,proof,"101",[dict(audit["101"][-1],**{field:"forged"})])
    with pytest.raises(ValueError,match="PREVIEW_PUBLICATION_MISMATCH"):
        build(report,dict(proof,report_hash="0"*64),"101",audit["101"])


def test_new_valid_evidence_changes_d_plan(tmp_path):
    report,proof,audit=records(2)
    original=build(report,proof,"401",audit["401"])["outcomes"][0]["plan"]
    def update(data):
        row=next(v for v in data["records"]["shop_stat"] if v["shopId"]==401 and v["statDate"]=="2026-11-21")
        row["pv"]+=17
    base,extension,pin,_=make(tmp_path,1,edit=update)
    final,receipt=bind(base,extension,pin)
    with pytest.raises(ValueError,match="REVIEW_SOURCE_MISMATCH"):
        build(final,receipt,"401",audit["401"])
    assert build(final,receipt,"401",[])["outcomes"][0]["plan"] is None
    item=build(final,receipt,"401",[make_review(final,receipt,extension,"401")])["outcomes"][0]["plan"]
    assert item["planId"]!=original["planId"] and item["signalHash"]!=original["signalHash"]
    assert next(v for v in item["observations"] if v["metric"]=="pv")["current"]["value"]==2642


def test_protected_signals_override_confirmation():
    report,proof,audit=records(2)
    assert build(report,proof,"502",[confirmed(audit["502"][0])])["outcomes"][0]["plan"] is None
    assert build(report,proof,"603",[confirmed(audit["603"][0])])["outcomes"][0]["status"]=="COLLECT_EVIDENCE"
