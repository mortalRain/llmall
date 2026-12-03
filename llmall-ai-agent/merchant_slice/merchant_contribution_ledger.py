"""Deterministic accounting over an explicitly isolated synthetic source."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import re

VERSION = "merchant-contribution-ledger.v1"
DATASET = "MERCHANT_UNIT_ECONOMICS_SYNTHETIC_V1"
SCOPE = "SYNTHETIC_ONLY"
MAX = (1 << 53) - 1
ZONE = timezone(timedelta(hours=8))
TOTALS = {
    "totalGrossMerchandise":"grossMerchandiseAmount", "totalCustomerPaid":"customerPaidAmount",
    "totalMerchantDiscount":"merchantFundedDiscount", "totalPlatformSubsidy":"platformFundedSubsidy",
    "totalRefund":"refundAmount", "totalPlatformSubsidyReversal":"platformSubsidyReversal",
    "totalNetSales":"merchantNetSales", "totalCOGS":"cogsAmount", "totalInventoryRecovery":"returnedInventoryRecovery",
    "totalPlatformCommission":"platformCommission", "totalPaymentFee":"paymentFee",
    "totalFulfillmentCost":"fulfillmentVariableCost", "totalOtherVariableCost":"otherVariableCost",
    "totalContribution":"contributionAmount",
}


class ContractError(ValueError):
    pass


def digest(value):
    encoded=json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode()
    return sha256(encoded).hexdigest()


def require(condition, reason):
    if not condition:
        raise ContractError(reason)


def bounded(number):
    require(abs(number)<=MAX,"AMOUNT_OVERFLOW")
    return number


def amount(value):
    require(type(value) is int and value>=0,"AMOUNT_MISSING_OR_INVALID")
    return bounded(value)


def timestamp(raw):
    try:
        parsed=datetime.fromisoformat(raw)
        require(parsed.tzinfo is not None,"EVENT_TIME_INVALID")
        return parsed.astimezone(ZONE)
    except (TypeError,ValueError) as exc:
        raise ContractError("EVENT_TIME_INVALID") from exc


def periods(anchor):
    try:
        (a,b),(c,d)=[tuple(date.fromisoformat(x) for x in pair) for pair in anchor["windows"]]
        require(a+timedelta(days=7)==b==c and c+timedelta(days=7)==d,"WINDOW_INVALID")
        cutoff=timestamp(anchor["observedThrough"])
        require(cutoff.date()>=d,"WINDOW_INVALID")
    except (KeyError,TypeError,ValueError) as exc:
        raise ContractError("WINDOW_INVALID") from exc
    return ((a,b),(c,d)),cutoff


def allocate(total, weights):
    """Largest remainders, with product ID as a stable tie-breaker."""
    denominator=sum(weights.values())
    if not denominator:
        require(total==0,"ALLOCATION_WITHOUT_BASIS")
        return dict.fromkeys(weights,0)
    quotients={sku:divmod(total*weight,denominator) for sku,weight in weights.items()}
    assigned={sku:q for sku,(q,_) in quotients.items()}
    remaining=total-sum(assigned.values())
    for sku in sorted(assigned,key=lambda key:(-quotients[key][1],key))[:remaining]:
        assigned[sku]+=1
    return assigned


class Evidence:
    def __init__(self):
        self.ids=defaultdict(set)

    def event(self, kind, row, order, refs):
        require(row.get("shopId")==order["shopId"] and row.get("orderId")==order["orderId"],
                "EVENT_SCOPE_MISMATCH")
        identifier=row.get("id")
        require(type(identifier) is str and bool(identifier),"EVENT_ID_MISSING")
        self.unique(kind,identifier)
        refs.append({"sourceType":kind,"sourceId":identifier,"sha256":digest(row)})

    def unique(self, kind, key):
        require(key not in self.ids[kind],"DUPLICATE_"+kind.upper())
        self.ids[kind].add(key)


def item_costs(order, evidence, refs):
    items={}
    for item in order["lines"]:
        sku=item["productId"]
        quantity=amount(item["quantity"])
        require(type(sku) is str and bool(sku) and sku not in items and quantity>0,"PRODUCT_LINE_INVALID")
        gross=bounded(quantity*amount(item["unitGross"]))
        entry=item.get("cost")
        cogs=None
        if entry is not None:
            evidence.event("cost",entry,order,refs)
            require(entry.get("productId")==sku and entry.get("source")=="SYNTHETIC_COST_LEDGER","UNTRUSTED_COGS")
            cogs=amount(entry.get("unitCOGS"))
        items[sku]={"productId":sku,"quantity":quantity,"gross":gross,"unitCOGS":cogs,
                    "cogs":bounded(cogs*quantity) if cogs is not None else None,"refund":0,"reversal":0,
                    "refundedBps":0,"returnedQty":0,"recovery":0}
    require(bool(items),"LINES_MISSING")
    return items


def promotion(order, evidence, refs, paid_at, cutoff, checkout_discount):
    voucher=order.get("voucher")
    if voucher is None:
        require(checkout_discount==0,"VOUCHER_EVIDENCE_MISSING")
        return 0,0
    state=voucher["state"]
    evidence.event("redemption" if state in {"SETTLED","REDEEMED_UNSETTLED"} else "voucher_event",voucher,order,refs)
    require(state in {"ISSUED","CLAIMED","EXPIRED","REDEEMED_UNSETTLED","SETTLED"},"VOUCHER_STATE_INVALID")
    actual=amount(voucher.get("actualDiscount"))
    if state in {"ISSUED","CLAIMED","EXPIRED"}:
        require(not actual and not checkout_discount and voucher.get("settlement") is None,"UNREDEEMED_AS_COST")
        return 0,0
    record=voucher.get("settlement")
    require(state=="SETTLED" and record is not None,"VOUCHER_NOT_SETTLED")
    evidence.event("settlement",record,order,refs)
    require(record.get("source")=="SYNTHETIC_PROMOTION_SETTLEMENT" and record["redemptionId"]==voucher["id"],
            "SETTLEMENT_SOURCE_INVALID")
    require(paid_at<=timestamp(record.get("at"))<cutoff,"SETTLEMENT_TIME_INVALID")
    merchant,platform=(amount(record.get(key)) for key in ("merchant","platform"))
    require(merchant<=actual and platform<=actual and merchant+platform==actual==checkout_discount,
            "DISCOUNT_FUNDING_MISMATCH")
    return merchant,platform


def apply_refunds(order, items, evidence, refs, paid_at, cutoff):
    refunds={}
    for event in sorted(order["refunds"],key=lambda row:(timestamp(row.get("at")),row.get("id",""))):
        evidence.event("refund",event,order,refs)
        sku=event["productId"]
        require(event["paymentId"]==order["payment"]["id"] and sku in items and event["status"]=="SETTLED",
                "REFUND_PAYMENT_MISMATCH")
        at=timestamp(event["at"])
        require(paid_at<=at<cutoff,"REFUND_CUTOFF_OR_TIME")
        item=items[sku]
        ratio=amount(event.get("shareBps"))
        cumulative=item["refundedBps"]+ratio
        require(0<ratio and cumulative<=10000,"REFUND_SHARE_INVALID")
        refund=amount(event.get("amount"))
        reversal=amount(event.get("subsidyReversal"))
        require(refund+item["refund"]<=item["paid"] and reversal+item["reversal"]<=item["platformDiscount"],
                "REFUND_EXCEEDS_ORIGINAL")
        require(refund+item["refund"]==item["paid"]*cumulative//10000 and
                reversal+item["reversal"]==item["platformDiscount"]*cumulative//10000,"REFUND_ALLOCATION_MISMATCH")
        if reversal:
            reversal_id=event.get("reversalId")
            require(type(reversal_id) is str and bool(reversal_id),"REVERSAL_EVIDENCE_MISSING")
            evidence.unique("reversal",reversal_id)
        else:
            require(event.get("reversalId") is None,"REVERSAL_WITHOUT_AMOUNT")
        item.update(refund=item["refund"]+refund,reversal=item["reversal"]+reversal,refundedBps=cumulative)
        refunds[event["id"]]=(sku,at)
    for event in order["returns"]:
        evidence.event("return",event,order,refs)
        linked=refunds.get(event.get("refundId"))
        require(linked and event.get("productId")==linked[0],"RETURN_REFUND_MISMATCH")
        require(linked[1]<=timestamp(event.get("at"))<cutoff,"RETURN_CUTOFF_OR_TIME")
        item=items[linked[0]]
        qty=amount(event.get("quantity"))
        item["returnedQty"]+=qty
        require(0<qty and item["returnedQty"]<=item["quantity"],"RETURN_QUANTITY_INVALID")
        recovery=amount(event.get("recovery"))
        require(event.get("source")=="SYNTHETIC_WAREHOUSE" and event.get("state") in {"RECOVERED","UNRECOVERABLE"},
                "RETURN_SOURCE_INVALID")
        if event["state"]=="UNRECOVERABLE":
            require(recovery==0,"UNRECOVERABLE_COST_CREDIT")
        else:
            require(item["unitCOGS"] is not None and recovery<=qty*item["unitCOGS"],"RETURN_RECOVERY_UNVERIFIED")
        item["recovery"]+=recovery


def build_order(order, anchor, window, cutoff, evidence):
    refs=[{"sourceType":"order","sourceId":order["orderId"],"sha256":digest(order)}]
    require(order["shopId"]==anchor["shopId"],"ORDER_SCOPE_MISMATCH")
    require(order["currency"]=="CNY" and order["unit"]=="CENT","CURRENCY_OR_UNIT_INVALID")
    evidence.unique("order",order["orderId"])
    payment=order["payment"]
    evidence.event("payment",payment,order,refs)
    paid_at=timestamp(payment.get("at"))
    require(payment["status"]=="SUCCEEDED" and paid_at<cutoff,"PAYMENT_NOT_VERIFIED")
    cohort=next((name for name,(start,stop) in zip(("previous","current"),window) if start<=paid_at.date()<stop),None)
    require(cohort is not None,"PAYMENT_OUTSIDE_WINDOWS")
    items=item_costs(order,evidence,refs)
    gross=bounded(sum(item["gross"] for item in items.values()))
    paid=amount(payment.get("amount"))
    require(paid<=gross,"CHECKOUT_AMOUNT_INVALID")
    merchant,platform=promotion(order,evidence,refs,paid_at,cutoff,gross-paid)
    discount=allocate(merchant+platform,{sku:item["gross"] for sku,item in items.items()})
    merchant_by_sku=allocate(merchant,discount)
    for sku,item in items.items():
        item.update(merchantDiscount=merchant_by_sku[sku],platformDiscount=discount[sku]-merchant_by_sku[sku],
                    paid=item["gross"]-discount[sku])
    apply_refunds(order,items,evidence,refs,paid_at,cutoff)
    fees=order["fees"]
    evidence.event("fees",fees,order,refs)
    costs=[amount(fees.get(key)) for key in ("commission","paymentFee","fulfillment","other")]
    refund=sum(x["refund"] for x in items.values())
    reversal=sum(x["reversal"] for x in items.values())
    recovery=sum(x["recovery"] for x in items.values())
    cogs=bounded(sum(x["cogs"] for x in items.values())) if all(x["cogs"] is not None for x in items.values()) else None
    net=bounded(paid+platform-refund-reversal)
    contribution=bounded(net-cogs+recovery-sum(costs)) if cogs is not None else None
    body={"ledgerVersion":VERSION,"taskId":anchor["taskId"],"shopId":order["shopId"],"orderId":order["orderId"],
          "productId":next(iter(items)) if len(items)==1 else None,"productIds":sorted(items),
          "paidAt":payment["at"],"currency":"CNY","currencyUnit":"CENT","window":cohort,
          "grossMerchandiseAmount":gross,"customerPaidAmount":paid,"merchantFundedDiscount":merchant,
          "platformFundedSubsidy":platform,"refundAmount":refund,"platformSubsidyReversal":reversal,
          "merchantNetSales":net,"cogsAmount":cogs,"returnedInventoryRecovery":recovery,
          **dict(zip(("platformCommission","paymentFee","fulfillmentVariableCost","otherVariableCost"),costs)),
          "contributionAmount":contribution,"evidenceStatus":"RECONCILED_SYNTHETIC" if cogs is not None else "COGS_MISSING",
          "sourceEvidenceRefs":refs,"lines":list(items.values())}
    return {**body,"ledgerHash":digest(body)}


def ratio(n,d):
    if n is None or d<=0:
        return {"status":"NOT_COMPUTABLE","numerator":n,"denominator":d}
    return {"status":"COMPUTABLE","numerator":n,"denominator":d}


def summarize(orders):
    result={}
    for name,key in TOTALS.items():
        values=[row[key] for row in orders]
        result[name]=bounded(sum(values)) if all(value is not None for value in values) else None
    count=len(orders)
    return {**result,"paidOrderCount":count,"sampleStatus":"ADEQUATE" if count>=30 else "NEEDS_EVIDENCE",
        "contributionMarginRate":ratio(result["totalContribution"],result["totalNetSales"]),
        "merchantDiscountExposureRate":ratio(result["totalMerchantDiscount"],result["totalGrossMerchandise"]),
        "refundRate":ratio(result["totalRefund"],result["totalCustomerPaid"]),
        "contributionPerPaidOrder":ratio(result["totalContribution"],count)}


def build_ledger(dataset, anchor):
    require(dataset.get("scope")==SCOPE and dataset.get("datasetVersion")==DATASET,"SYNTHETIC_SCOPE_REQUIRED")
    require(anchor.get("ledgerVersion")==VERSION,"LEDGER_VERSION_INVALID")
    require(anchor.get("ownerCurrent") is True,"OWNER_REQUIRED")
    require(anchor.get("datasetHash")==digest(dataset),"DATASET_DIGEST_MISMATCH")
    require(bool(re.fullmatch(r"[0-9a-f]{64}",anchor.get("reportHash",""))) and
            all(isinstance(anchor.get(key),str) and anchor[key] for key in ("taskId","shopId","checkpointId")) and
            all(type(anchor.get(k)) is int and anchor[k]>0 for k in ("reportVersion","reviewVersion")),"ANCHOR_INVALID")
    windows,cutoff=periods(anchor)
    try:
        evidence=Evidence()
        orders=[build_order(order,anchor,windows,cutoff,evidence) for order in dataset["orders"]]
    except (KeyError,TypeError) as exc:
        raise ContractError("SOURCE_FIELD_MISSING_OR_INVALID") from exc
    require(bool(orders),"ORDERS_MISSING")
    body={"contractVersion":VERSION,"scope":SCOPE,"binding":dict(anchor),"orders":orders,
          "windows":{name:summarize([order for order in orders if order["window"]==name]) for name in ("previous","current")},
          "profitabilityEvidenceStatus":"NOT_ESTABLISHED","realEffectEvidenceStatus":"NOT_ESTABLISHED"}
    return {**body,"ledgerHash":digest(body)}


def read_current(ledger, authority):
    """Return only the exact publication chosen by the caller's trusted read context."""
    require(authority.get("ownerCurrent") is True,"OWNER_REQUIRED")
    require(authority.get("ledgerVersion")==VERSION,"LEDGER_VERSION_INVALID")
    require(ledger["binding"]==authority,"STALE_OR_FOREIGN_LEDGER")
    require(ledger["ledgerHash"]==digest({k:v for k,v in ledger.items() if k!="ledgerHash"}),"LEDGER_DIGEST_MISMATCH")
    return ledger
