from copy import deepcopy
from pathlib import Path
import runpy
import pytest
from voucher_cost_ledger import build, verify
from discount_cost_assessment import classify, qualify

ROOT=Path(__file__).resolve().parents[3]
fixture=runpy.run_path(str(ROOT/"make_wp7_fixture.py"))


def source(group,shop):
    ds=fixture["make"](group)
    binding={"shopId":str(shop),"taskId":"task","runId":"run","generationId":"generation","fence":1,
      "datasetHash":ds["meta"]["datasetHash"],"previousWindow":["2026-11-13","2026-11-20"],"currentWindow":["2026-11-20","2026-11-27"]}
    return ds,binding


@pytest.mark.parametrize("group,shop,expected", [
    (0,707,"COST_PRESSURE_REVIEW"),(0,708,"NORMAL_COST_RANGE"),(0,709,"REFUND_RECONCILIATION_REQUIRED"),
    (1,717,"COLLECT_EVIDENCE"),(1,718,"COST_PRESSURE_REVIEW"),(1,719,"REFUND_RECONCILIATION_REQUIRED")])
def test_scenario_matrix(group,shop,expected):
    ds,stamp=source(group,shop)
    result=build(ds,stamp)
    verify(result,stamp)
    assert classify(result)["status"]==expected
    outcome=qualify(classify(result),"OWNER_CONFIRMED")
    assert outcome["effectEvidenceStatus"]=="NOT_ESTABLISHED"
    assert (outcome["status"]=="READY_FOR_WP9_DESIGN")== (shop in (707,718))


@pytest.mark.parametrize("error", ["DUPLICATE_REDEMPTION","MISSING_PAYMENT","REFUND_EXCEEDS_PAID","WINDOW_MISMATCH",
                   "CROSS_SHOP_ROW","CHECKOUT_DISCOUNT_MISMATCH"])
def test_invalid_ledger_fails_closed(error):
    ds,stamp=source(0,707)
    r=ds["records"]
    config=ds["configuration"]["voucherResearch"]
    if error=="DUPLICATE_REDEMPTION":
        row=next(v for v in r["user_voucher"] if v["shopId"]==707)
        r["user_voucher"].append(deepcopy(row))
    elif error=="MISSING_PAYMENT":
        row=next(v for v in r["pay_order"] if v["shopId"]==707 and v["paySuccessTime"])
        r["pay_order"].remove(row)
    elif error=="REFUND_EXCEEDS_PAID":
        config["partialRefunds"][0]["amountCents"]=10**7
    elif error=="WINDOW_MISMATCH":
        stamp["previousWindow"][1]="2026-11-21"
    elif error=="CROSS_SHOP_ROW":
        next(v for v in config["checkout"] if v["shopId"]==707)["shopId"]=708
    else:
        next(v for v in config["checkout"] if v["shopId"]==707)["actualDiscountCents"]+=1
    stamp["datasetHash"]=fixture["rehash"](ds)["meta"]["datasetHash"]
    result=build(ds,stamp)
    assert result["reconciliationStatus"]=="NEEDS_RECONCILIATION"
    assert error in result["issues"]
    assert qualify(classify(result),"OWNER_CONFIRMED")["status"]=="NEEDS_RECONCILIATION"


def test_unredeemed_nominal_value_is_excluded_and_deferred_blocks():
    ds,stamp=source(0,707)
    result=build(ds,stamp)
    for period in ("previous","current"):
        rows=result["windows"][period]
        assert rows["metrics"]["issuedCount"]>rows["metrics"]["redemptionCount"]
        assert rows["metrics"]["actualDiscountCents"]==sum(r["actualDiscountCents"] for r in rows["orders"])
    assessed=classify(result)
    assert qualify(assessed,"DEFERRED")["status"]=="BLOCKED_BY_REVIEW_STATE"
    assert qualify(assessed,"DISPUTED")["status"]=="BLOCKED_BY_REVIEW_STATE"
    result["windows"]["current"]["metrics"]["actualDiscountCents"]+=1
    with pytest.raises(ValueError,match="VOUCHER_LEDGER_DIGEST_MISMATCH"):
        verify(result,stamp)
