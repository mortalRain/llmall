import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from discount_cost_control_strategy import preview, threshold_result
from marketing_projection import hashed

ARCHIVE=Path(__file__).resolve().parents[4]/"AGENT-NEXT55-WP7/CHATGPT-REVIEW-PACKAGE.zip"

def sealed(name):
    with ZipFile(ARCHIVE) as z:
        return json.loads(z.read(name))

def observation(shop):
    if shop=="303":
        return sealed("evidence/ORIGINAL-C-DEFERRED.json")["output"]
    group=1 if int(shop)<710 else 2
    batch=sealed(f"evidence/gateway-{group}/RESEARCH-RESULTS.json")
    return batch["confirmed"] if shop in ("707","718") else batch["initial"][shop]

@pytest.mark.parametrize("shop,expected,action",[
 ("707","DESIGN_ELIGIBLE","PAUSE_NEW_ISSUANCE"),("708","NO_ACTION","HOLD_CURRENT_POLICY"),
 ("709","REFUND_RECONCILIATION_FIRST","REFUND_RECONCILIATION_FIRST"),
 ("717","NEEDS_EVIDENCE","COLLECT_EVIDENCE"),("718","DESIGN_ELIGIBLE","PAUSE_NEW_ISSUANCE"),
 ("719","REFUND_RECONCILIATION_FIRST","REFUND_RECONCILIATION_FIRST"),("303","REVIEW_REQUIRED","HOLD_CURRENT_POLICY")])
def test_published_preview(shop,expected,action):
    source=observation(shop)
    result=preview(source)
    assert result==preview(source)
    assert result["eligibility"]["status"]==expected and result["recommendedAction"]==action
    assert result["decisionHash"]==hashed({k:v for k,v in result.items() if k!="decisionHash"})
    assert result["binding"]["shopId"]==shop
    assert not result["executionAllowed"] and not result["profitOptimizationAllowed"]

@pytest.mark.parametrize("case",["deferred","newer"])
def test_reassessment_changes_digest_and_never_inherits(case):
    group=sealed("evidence/gateway-1/RESEARCH-RESULTS.json")
    result=preview(group[case])
    assert result["eligibility"]["status"]=="REVIEW_REQUIRED"
    assert result["decisionHash"]!=preview(group["confirmed"])["decisionHash"]
    if case=="newer":
        assert result["binding"]["reviewId"] is None

@pytest.mark.parametrize("field",["shopId","checkpointId","ledgerHash","reviewId"])
def test_tampered_input_is_not_used(field):
    value=observation("707")
    value[field]="elsewhere"
    with pytest.raises(ValueError,match="DESIGN_SOURCE_BINDING"):
        preview(value)

def test_threshold_guards_and_recovery():
    assert threshold_result(observation("717")["assessment"]["metrics"],0,0,0)=="COLLECT_EVIDENCE"
    assert threshold_result(observation("707")["assessment"]["metrics"],545,300,500)=="NORMAL_COST_RANGE"
    data=observation("719")["assessment"]["metrics"]
    assert threshold_result(data,400,300,500)=="REFUND_RECONCILIATION_REQUIRED"
    data["current"]["refundShareBps"]=data["previous"]["refundShareBps"]
    assert threshold_result(data,400,300,500)=="COST_PRESSURE_REVIEW"
    data["current"]["discountCostShareBps"]=data["previous"]["discountCostShareBps"]
    assert threshold_result(data,400,300,500)=="NORMAL_COST_RANGE"
