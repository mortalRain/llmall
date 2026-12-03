from copy import deepcopy
import pytest

from merchant_contribution_ledger import ContractError, build_ledger, digest, read_current


def fixture():
    def event(kind, **body):
        return {"id": kind+"-1", "shopId":"707", "orderId":"O1", **body}
    order={"orderId":"O1","shopId":"707","currency":"CNY","unit":"CENT",
           "lines":[{"productId":"SKU1","quantity":2,"unitGross":500,
                     "cost":event("cost",productId="SKU1",unitCOGS=200,source="SYNTHETIC_COST_LEDGER")}],
           "payment":event("pay", status="SUCCEEDED",amount=800,at="2026-11-22T12:00:00+08:00"),
           "voucher":event("redeem",voucherId="V1",state="SETTLED",actualDiscount=200,
               settlement=event("settlement",redemptionId="redeem-1",merchant=125,platform=75,
                                at="2026-11-23T12:00:00+08:00",source="SYNTHETIC_PROMOTION_SETTLEMENT")),
           "fees":event("fees",commission=30,paymentFee=10,fulfillment=50,other=5),
           "refunds":[event("refund",paymentId="pay-1",productId="SKU1",status="SETTLED",
              at="2026-11-29T12:00:00+08:00",shareBps=5000,amount=400,subsidyReversal=37,
              reversalId="rev-1")],
           "returns":[event("return",productId="SKU1",refundId="refund-1",quantity=1,
              at="2026-11-30T12:00:00+08:00",state="RECOVERED",recovery=200,source="SYNTHETIC_WAREHOUSE")]}
    ds={"datasetVersion":"MERCHANT_UNIT_ECONOMICS_SYNTHETIC_V1","scope":"SYNTHETIC_ONLY","orders":[order]}
    anchor={"taskId":"syn-task","shopId":"707","reportHash":"a"*64,"checkpointId":"syn-checkpoint",
        "reportVersion":1,"reviewVersion":2,"ownerCurrent":True,"observedThrough":"2026-12-07T00:00:00+08:00",
        "windows":[["2026-11-13","2026-11-20"],["2026-11-20","2026-11-27"]],"ledgerVersion":"merchant-contribution-ledger.v1"}
    return ds,anchor


def prepare(ds,anchor):
    return build_ledger(ds,{**anchor,"datasetHash":digest(ds)})


@pytest.mark.parametrize("field,value",[
 ("grossMerchandiseAmount",1000),("customerPaidAmount",800),("merchantFundedDiscount",125),
 ("platformFundedSubsidy",75),("refundAmount",400),("platformSubsidyReversal",37),("merchantNetSales",438),
 ("cogsAmount",400),("returnedInventoryRecovery",200),("platformCommission",30),("paymentFee",10),
 ("fulfillmentVariableCost",50),("otherVariableCost",5),("contributionAmount",143)])
def test_independent_order_arithmetic(field,value):
    ds,anchor=fixture()
    assert prepare(ds,anchor)["orders"][0][field]==value


@pytest.mark.parametrize("operation,reason",[
 ("duplicateOrder","DUPLICATE_ORDER"),("duplicateRefund","DUPLICATE_REFUND"),
 ("duplicateRedemption","DUPLICATE_REDEMPTION"),("duplicateSettlement","DUPLICATE_SETTLEMENT"),
 ("duplicatePlatformReversal","DUPLICATE_REVERSAL"),("coin","CURRENCY_OR_UNIT_INVALID"),
 ("foreignOrder","ORDER_SCOPE_MISMATCH"),("foreignFee","EVENT_SCOPE_MISMATCH"),
 ("foreignRefund","EVENT_SCOPE_MISMATCH"),("foreignCOGS","EVENT_SCOPE_MISMATCH"),
 ("misaligned","WINDOW_INVALID"),("outside","PAYMENT_OUTSIDE_WINDOWS"),
 ("refundLate","REFUND_CUTOFF_OR_TIME"),("refundOver","REFUND_EXCEEDS_ORIGINAL"),
 ("unlinked","REFUND_PAYMENT_MISMATCH"),("badShare","REFUND_SHARE_INVALID"),
 ("incorrectRefund","REFUND_ALLOCATION_MISMATCH"),("wrongSubsidyReversal","REFUND_ALLOCATION_MISMATCH"),
 ("negativeCOGS","AMOUNT_MISSING_OR_INVALID"),("badCOGS","UNTRUSTED_COGS"),
 ("missingFee","AMOUNT_MISSING_OR_INVALID"),("floatFee","AMOUNT_MISSING_OR_INVALID"),
 ("tooMuch","AMOUNT_OVERFLOW"),("noneSubsidy","AMOUNT_MISSING_OR_INVALID"),
 ("unsupportedSource","SETTLEMENT_SOURCE_INVALID"),("merchantOver","DISCOUNT_FUNDING_MISMATCH"),
 ("fundingDisagree","DISCOUNT_FUNDING_MISMATCH"),("unsettled","VOUCHER_NOT_SETTLED"),
 ("unusedAsCost","UNREDEEMED_AS_COST"),("unrecoverableCredit","UNRECOVERABLE_COST_CREDIT"),
 ("unverifiedReturn","RETURN_SOURCE_INVALID"),("wrongReturn","RETURN_REFUND_MISMATCH"),
 ("returnOver","RETURN_QUANTITY_INVALID"),("costRecoveryOver","RETURN_RECOVERY_UNVERIFIED"),
 ("paymentPending","PAYMENT_NOT_VERIFIED"),("wrongScope","SYNTHETIC_SCOPE_REQUIRED"),
])
def test_financial_rejection(operation,reason):
    ds,anchor=fixture()
    order=ds["orders"][0]
    ref=order["refunds"][0]
    cost=order["lines"][0]["cost"]
    voucher=order["voucher"]
    settlement=voucher["settlement"]
    return_event=order["returns"][0]
    if operation in {"duplicateRedemption","duplicateSettlement"}:
        copied=deepcopy(order)
        copied["orderId"]="O2"
        for entry in [copied["payment"],copied["fees"],copied["lines"][0]["cost"],
                      copied["voucher"],copied["voucher"]["settlement"]]:
            entry["orderId"]="O2"
        for entry in [copied["payment"],copied["fees"],copied["lines"][0]["cost"]]:
            entry["id"]+="-other"
        if operation=="duplicateSettlement":
            copied["voucher"]["id"]+="-other"
            copied["voucher"]["settlement"]["redemptionId"]=copied["voucher"]["id"]
        copied["refunds"]=[]
        copied["returns"]=[]
        ds["orders"].append(copied)
    elif operation=="duplicateOrder": ds["orders"].append(deepcopy(order))
    elif operation=="duplicateRefund": order["refunds"].append(deepcopy(ref))
    elif operation=="duplicatePlatformReversal":
        order["refunds"].append(dict(ref,id="refund-2",subsidyReversal=38))
    elif operation=="coin": order["unit"]="YUAN"
    elif operation=="foreignOrder": order["shopId"]="709"
    elif operation=="foreignFee": order["fees"]["shopId"]="709"
    elif operation=="foreignRefund": ref["shopId"]="709"
    elif operation=="foreignCOGS": cost["shopId"]="709"
    elif operation=="misaligned": anchor["windows"][1][0]="2026-11-19"
    elif operation=="outside": order["payment"]["at"]="2026-10-01T08:00:00+08:00"
    elif operation=="refundLate": ref["at"]="2026-12-07T08:00:00+08:00"
    elif operation=="refundOver": ref["amount"]=801
    elif operation=="unlinked": ref["paymentId"]="another-payment"
    elif operation=="badShare": ref["shareBps"]=10001
    elif operation=="incorrectRefund": ref["amount"]=399
    elif operation=="wrongSubsidyReversal": ref["subsidyReversal"]=36
    elif operation=="negativeCOGS": cost["unitCOGS"]=-1
    elif operation=="badCOGS": cost["source"]="SALE_PRICE"
    elif operation=="missingFee": order["fees"].pop("commission")
    elif operation=="floatFee": order["fees"]["paymentFee"]=1.5
    elif operation=="tooMuch": order["lines"][0]["unitGross"]=2**52
    elif operation=="noneSubsidy": settlement.pop("platform")
    elif operation=="unsupportedSource": settlement["source"]="VOUCHER_FACE_VALUE"
    elif operation=="merchantOver": settlement["merchant"]=201
    elif operation=="fundingDisagree": settlement["platform"]=60
    elif operation=="unsettled": voucher["state"]="REDEEMED_UNSETTLED"
    elif operation=="unusedAsCost": voucher["state"]="ISSUED"
    elif operation=="unrecoverableCredit": return_event["state"]="UNRECOVERABLE"
    elif operation=="unverifiedReturn": return_event["source"]="PREDICTION"
    elif operation=="wrongReturn": return_event["refundId"]="another-refund"
    elif operation=="returnOver": return_event["quantity"]=3
    elif operation=="costRecoveryOver": return_event["recovery"]=201
    elif operation=="paymentPending": order["payment"]["status"]="PENDING"
    elif operation=="wrongScope": ds["scope"]="LIVE"
    with pytest.raises(ContractError,match="^"+reason+"$"):
        prepare(ds,anchor)


def test_missing_cogs_downgrades_summary():
    ds,anchor=fixture()
    order=ds["orders"][0]
    order["lines"][0].pop("cost")
    order["returns"]=[]
    value=prepare(ds,anchor)
    assert value["orders"][0]["contributionAmount"] is None
    assert value["orders"][0]["evidenceStatus"]=="COGS_MISSING"
    assert value["windows"]["current"]["totalContribution"] is None
    assert value["windows"]["current"]["contributionMarginRate"]["status"]=="NOT_COMPUTABLE"
    assert value["windows"]["current"]["totalNetSales"]==438


def test_full_refund_zero_net_rejects_rate_but_preserves_cost():
    ds,anchor=fixture()
    r=ds["orders"][0]["refunds"][0]
    r.update(shareBps=10000,amount=800,subsidyReversal=75)
    value=prepare(ds,anchor)["windows"]["current"]
    assert value["totalNetSales"]==0 and value["totalContribution"]==-295
    assert value["contributionMarginRate"]=={"status":"NOT_COMPUTABLE","numerator":-295,"denominator":0}


def test_no_recovery_when_warehouse_returns_zero():
    ds,anchor=fixture()
    ds["orders"][0]["returns"][0].update(state="UNRECOVERABLE",recovery=0)
    assert prepare(ds,anchor)["orders"][0]["contributionAmount"]==-57


@pytest.mark.parametrize("state",["ISSUED","CLAIMED","EXPIRED"])
def test_nominal_voucher_excluded(state):
    ds,anchor=fixture()
    order=ds["orders"][0]
    order["voucher"].update(state=state,actualDiscount=0,settlement=None,faceAmount=875)
    order["payment"]["amount"]=1000
    order["refunds"]=order["returns"]=[]
    row=prepare(ds,anchor)["orders"][0]
    assert (row["merchantFundedDiscount"],row["platformFundedSubsidy"],row["merchantNetSales"])==(0,0,1000)


@pytest.mark.parametrize("merchant,platform,net",[(200,0,800),(0,200,1000),(125,75,875)])
def test_funding_bearers(merchant,platform,net):
    ds,anchor=fixture()
    order=ds["orders"][0]
    order["voucher"]["settlement"].update(merchant=merchant,platform=platform)
    order["refunds"]=order["returns"]=[]
    result=prepare(ds,anchor)["orders"][0]
    assert result["merchantNetSales"]==net
    assert result["contributionAmount"]==net-495


def test_multiline_integer_rounding_and_partial_return():
    ds,anchor=fixture()
    order=ds["orders"][0]
    order["lines"][0]["unitGross"]=300
    order["lines"].append({"productId":"SKU2","quantity":1,"unitGross":400,
                           "cost":dict(order["lines"][0]["cost"],id="cost-2",productId="SKU2",unitCOGS=180)})
    order["refunds"][0].update(amount=240,subsidyReversal=22)
    row=prepare(ds,anchor)["orders"][0]
    assert [item["paid"] for item in row["lines"]]==[480,320]
    assert [item["merchantDiscount"] for item in row["lines"]]==[75,50]
    assert [item["platformDiscount"] for item in row["lines"]]==[45,30]
    assert row["refundAmount"]==240 and row["returnedInventoryRecovery"]==200


def test_cumulative_odd_cent_reversal():
    ds,anchor=fixture()
    order=ds["orders"][0]
    order["refunds"].append(dict(order["refunds"][0],id="refund-2",reversalId="rev-2",subsidyReversal=38))
    row=prepare(ds,anchor)["orders"][0]
    assert row["refundAmount"]==800 and row["platformSubsidyReversal"]==75

@pytest.mark.parametrize("field,new",[
 ("checkpointId","other"),("reportVersion",2),("reviewVersion",4),("reportHash","b"*64),("shopId","709"),
 ("datasetHash","b"*64),("ledgerVersion","merchant-contribution-ledger.v2"),("ownerCurrent",False)])
def test_old_publication_rejected(field,new):
    ds,anchor=fixture()
    value=prepare(ds,anchor)
    current={**value["binding"],field:new}
    issue={"ownerCurrent":"OWNER_REQUIRED","ledgerVersion":"LEDGER_VERSION_INVALID"}.get(field,"STALE_OR_FOREIGN_LEDGER")
    with pytest.raises(ContractError,match=issue):
        read_current(value,current)


def test_idempotent_snapshot_and_binding_change_digest():
    ds,anchor=fixture()
    initial=prepare(ds,anchor)
    assert initial==prepare(deepcopy(ds),deepcopy(anchor))
    assert read_current(initial,initial["binding"])==initial
    assert prepare(ds,{**anchor,"checkpointId":"next"})["ledgerHash"]!=initial["ledgerHash"]


def test_source_digest_tamper_and_ledger_tamper():
    ds,anchor=fixture()
    value=prepare(ds,anchor)
    ds["orders"][0]["fees"]["other"]=1
    with pytest.raises(ContractError,match="DATASET_DIGEST_MISMATCH"):
        build_ledger(ds,value["binding"])
    value["orders"][0]["merchantNetSales"]=99
    with pytest.raises(ContractError,match="LEDGER_DIGEST_MISMATCH"):
        read_current(value,value["binding"])
