from pathlib import Path
from zipfile import ZipFile
import json

import pytest
from marketing_projection import hashed
from marketing_contract import decode
from strategy_fit_preview import build, resolve

ROOT = Path(__file__).resolve().parents[4]
REVIEW = ROOT / "AGENT-NEXT55-WP4/CHATGPT-REVIEW-PACKAGE.zip"
FROZEN = ROOT / "AGENT-NEXT53-R1/a0-frozen-source"


def evidence(group):
    with ZipFile(REVIEW) as fixture:
        name = f"evidence/gateway-{group}"
        report = json.loads(fixture.read(f"{name}/WORKER-RAW-REPORT.json"))
        proof = json.loads(fixture.read(f"{name}/WORKER-PUBLICATION.json"))
        chrome = json.loads(fixture.read(f"{name}/CHROME.json"))
    receipt = {**proof["receipt"], "checkpoint_id": proof["checkpoint"],
               "dataset_hash": report["marketingEvidence"]["manifest"]["source"]["datasetHash"]}
    assert hashed(report) == receipt["report_hash"]
    capsule = report["marketingEvidence"]
    projection = decode({k:v for k,v in report.items() if k != "marketingEvidence"}, capsule, receipt["dataset_hash"])
    return report, receipt, projection, chrome


def records(group):
    report, receipt, projection, chrome = evidence(group)
    rows = {}
    for body in projection["businessSignals"]["stores"]:
        shop = body["binding"]["shopId"]
        signal = body["signals"][0]
        rows[shop] = [{"taskId": report["task_id"], "shopId":shop, "reportHash":receipt["report_hash"],
           "checkpointId":receipt["checkpoint_id"], "signalHash":body["signalSetHash"], "signalCode":signal["signalCode"],
           "evidenceRefs":signal["evidenceRefs"], "reviewerId":"7001", "reviewId":row["reviewId"],
           "reviewVersion":row["version"], "reviewAction":row["action"], "signalContractVersion":"business-signal-contract.v1"}
           for row in chrome["selectedReviews"] if row["shop"]==shop]
    return report,receipt,rows


@pytest.mark.parametrize("group,expected", [(1,["DISPUTED","EVIDENCE_PENDING","DEFERRED"]),
    (2,["NO_COMPATIBLE_STRATEGY","NO_ACTION","COLLECT_EVIDENCE"])])
def test_signed_wp4_six_store_results(group,expected):
    report,receipt,rows=records(group)
    previews=[build(report,receipt,shop,list(reversed(audit)),FROZEN)["previews"][0]
              for shop,audit in rows.items()]
    assert [row["matchStatus"] for row in previews] == expected
    assert all(p["strategyCode"] is None and not p["mayEvaluateStrategyFit"] for p in previews)
    if group==1:
        assert previews[0]["reviewVersion"]==2 and previews[0]["decisionState"]=="DISPUTED"
    else:
        assert previews[0]["decisionState"]=="OWNER_CONFIRMED"
        assert "SIGNAL_NOT_SUPPORTED_BY_CATALOG" in previews[0]["unmetConditions"]


def test_order_ties_and_invalid_binding_fail_closed():
    report,receipt,rows=records(1)
    current=rows["101"][-1]
    assert resolve(rows["101"])[0]["reviewVersion"]==2
    with pytest.raises(ValueError,match="REVIEW_VERSION_CONFLICT"):
        resolve([current,dict(current,reviewAction="DEFER_REVIEW")])
    for field,value in (("shopId","202"),("checkpointId","invalid"),("reportHash","0"*64),("signalHash","0"*64)):
        with pytest.raises(ValueError,match="REVIEW_SOURCE_MISMATCH"):
            build(report,receipt,"101",[dict(current,**{field:value})],FROZEN)


@pytest.mark.parametrize("shop,status", [("401","NO_COMPATIBLE_STRATEGY"),("502","NO_ACTION"),("603","COLLECT_EVIDENCE")])
def test_confirmation_cannot_override_frozen_rules(shop,status):
    report,receipt,rows=records(2)
    assert build(report,receipt,shop,[dict(rows[shop][0],reviewAction="CONFIRM_ISSUE")],FROZEN)["previews"][0]["matchStatus"]==status


def test_unreviewed_reports_and_repeat_reads():
    report,receipt,rows=records(1)
    initial=build(report,receipt,"101",[],FROZEN)
    assert initial["previews"][0]["decisionState"]=="REVIEW_PENDING"
    assert initial == build(report,receipt,"101",[],FROZEN)
    assert initial["previews"][0]["previewId"] != build(report,receipt,"101",rows["101"],FROZEN)["previews"][0]["previewId"]

@pytest.mark.parametrize("shop", ["101","202","303"])
def test_confirmed_clones_cannot_manufacture_generic_voucher(shop):
    report, receipt, audit = records(1)
    earlier = audit[shop][-1]
    confirmed = dict(earlier,reviewVersion=earlier["reviewVersion"]+1,reviewAction="CONFIRM_ISSUE")
    preview = build(report,receipt,shop,[confirmed,earlier],FROZEN)["previews"][0]
    assert preview["decisionState"]=="OWNER_CONFIRMED"
    assert preview["matchStatus"]=="NO_COMPATIBLE_STRATEGY" and preview["strategyCode"] is None
    assert "PUBLISHED_SIGNAL_EVIDENCE" in preview["matchedConditions"]
    assert "WP9_QUALITY_GATE_UNAVAILABLE" in preview["unmetConditions"]


def test_blocked_coverage_confirmation_cannot_allocate_budget(tmp_path):
    from test_wp55_business_signals import make, receipt as bind
    def remove_day(dataset):
        dataset["records"]["synthetic_source_coverage"][0]["missingDates"]=["2026-11-19"]
    report, extension, pin, _ = make(tmp_path,0,edit=remove_day)
    final, receipt = bind(report,extension,pin)
    capsule=decode(report,extension,pin)
    signal_set=capsule["businessSignals"]["stores"][0]
    signal=signal_set["signals"][0]
    row={"taskId":final["task_id"], "shopId":"101", "reportHash":receipt["report_hash"],
        "checkpointId":receipt["checkpoint_id"],"signalHash":signal_set["signalSetHash"],
        "signalCode":signal["signalCode"],"evidenceRefs":signal["evidenceRefs"],
        "reviewerId":"7001","reviewId":"12345678-1234-1234-8234-123456789abc","reviewVersion":1,
        "reviewAction":"CONFIRM_ISSUE","signalContractVersion":"business-signal-contract.v1"}
    fit=build(final,receipt,"101",[row],FROZEN)["previews"][0]
    assert fit["matchStatus"]=="COLLECT_EVIDENCE" and fit["strategyCode"] is None
    assert not fit["budgetEligibility"]["eligible"]
