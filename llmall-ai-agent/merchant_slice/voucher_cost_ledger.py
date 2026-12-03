"""Reconcile the explicitly versioned synthetic checkout and refund feeds at publication."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from marketing_projection import hashed

KEY = "voucherCostLedgerEvidence"
CONTRACT = "voucher-cost-ledger-evidence.v1"
SOURCE = "voucher-cost-ledger-source.v1"
ZONE = timezone(timedelta(hours=8))
PERIODS = ("previous", "current")
FEEDS = {"orders","items","payments","claims","issuance","checkout","fullRefunds","partialRefunds"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def integer(value):
    require(type(value) is int and 0 <= value <= 9_007_199_254_740_991,"AMOUNT_MISSING_OR_INVALID")
    return value


def when(value):
    parsed=datetime.fromisoformat(value)
    require(parsed.utcoffset() is not None,"EVENT_TIME_UNVERIFIED")
    return parsed.astimezone(ZONE)


def scoped(rows,sid,order_ids=None,field=None):
    selected=[]
    for row in rows:
        associated=order_ids is not None and row.get(field) in order_ids
        if row.get("shopId")==sid or associated:
            require(row.get("shopId")==sid and (order_ids is None or associated),"CROSS_SHOP_ROW")
            selected.append(row)
    return selected


def index(rows,field,error):
    result={}
    for row in rows:
        key=row[field]
        require(type(key) is int and key>0 and key not in result,error)
        result[key]=row
    return result


def source(table,row):
    return {"sourceId":f"SYNTH:{table}:{row['id']}","sha256":hashed(row)}


def window_dates(binding,config):
    a,b=map(date.fromisoformat,binding["previousWindow"])
    c,d=map(date.fromisoformat,binding["currentWindow"])
    require(a+timedelta(days=7)==b==c and c+timedelta(days=7)==d,"WINDOW_MISMATCH")
    require(config["contractVersion"]==SOURCE and config["timezone"]=="Asia/Shanghai","SOURCE_VERSION_INVALID")
    rows=[v for v in config["coverage"] if v["shopId"]==int(binding["shopId"])]
    require(len(rows)==1,"SOURCE_COVERAGE_MISSING")
    cover=rows[0]
    require(cover["start"]==str(a) and cover["end"]==str(d),"WINDOW_MISMATCH")
    require(set(cover["feeds"])==FEEDS and when(cover["observedThrough"]).date()>=d,"SOURCE_COVERAGE_MISSING")
    return {"previous":(a,b),"current":(c,d)},cover


def in_window(value,window):
    return window[0]<=when(value).date()<window[1]


def summarize(window):
    rows=window["orders"]
    paid=sum(r["paidAmountCents"] for r in rows)
    refunded=sum(r["refundAmountCents"] for r in rows)
    discount=sum(r["actualDiscountCents"] for r in rows)
    gross=sum(r["grossBeforeDiscountCents"] for r in rows)
    return {"issuedCount":len(window["issues"]),"claimedCount":len(window["claims"]),
            "redemptionCount":sum(r["redemptionId"] is not None for r in rows),"paidOrderCount":len(rows),
            "actualDiscountCents":discount,"grossBeforeDiscountCents":gross,
            "paidAmountCents":paid,"refundAmountCents":refunded,"netReceiptsCents":paid-refunded,
            "legacyFullRefundCents":sum(f["amountCents"] for r in rows for f in r["refunds"] if f["stream"]=="fullRefunds"),
            "researchPartialRefundCents":sum(f["amountCents"] for r in rows for f in r["refunds"] if f["stream"]=="partialRefunds"),
            "discountCostShareBps":discount*10000//gross if gross else None,
            "refundShareBps":refunded*10000//paid if paid else None,
            "avgDiscountPerPaidOrderCentsFloor":discount//len(rows) if rows else None}


def collect(ds,binding):
    sid=int(binding["shopId"])
    r=ds["records"]
    cfg=ds["configuration"]["voucherResearch"]
    stamps,coverage=window_dates(binding,cfg)
    orders=index(scoped(r["orders"],sid),"id","DUPLICATE_ORDER")
    ids=set(orders)
    paid=index(scoped(r["pay_order"],sid,ids,"bizOrderNo"),"bizOrderNo","DUPLICATE_PAYMENT")
    index(paid.values(),"payOrderNo","DUPLICATE_PAYMENT")
    checkout=index(scoped(cfg["checkout"],sid,ids,"orderId"),"orderId","DUPLICATE_CHECKOUT")
    detail_rows=scoped(r["order_detail"],sid,ids,"orderId")
    index(detail_rows,"id","DUPLICATE_ORDER_DETAIL")
    details=defaultdict(list)
    for row in detail_rows:
        details[row["orderId"]].append(row)
    vouchers=index(scoped(r["voucher"],sid),"id","DUPLICATE_VOUCHER")
    claims=index(scoped(r["user_voucher"],sid),"id","DUPLICATE_REDEMPTION")
    used=index((v for v in claims.values() if v["status"]==2),"orderId","DUPLICATE_REDEMPTION")
    issues=index(scoped(cfg["issued"],sid),"id","DUPLICATE_ISSUE")
    issued_claim=index((v for v in issues.values() if v["claimId"] is not None),"claimId","DUPLICATE_ISSUE_CLAIM")
    for issue in issues.values():
        voucher=vouchers.get(issue["voucherId"])
        require(voucher is not None and integer(issue["faceAmountCents"])==integer(voucher["actualValue"]),
                "ISSUE_VOUCHER_MISMATCH")
        if issue["claimId"] is not None:
            require(issue["claimId"] in claims,"ISSUE_CLAIM_MISMATCH")
        when(issue["issuedAt"])
    for cid,claim in claims.items():
        linked=issued_claim.get(cid)
        require(linked is not None and linked["voucherId"]==claim["voucherId"]
                and when(linked["issuedAt"])<=when(claim["receiveTime"]),"ISSUE_CLAIM_MISMATCH")
        if cid in [v["id"] for v in used.values()]:
            require(claim["orderId"] in orders,"REDEMPTION_ORDER_MISSING")
    refunds=defaultdict(list)
    seen=set()
    streams=(("fullRefunds","synthetic_refund_event",r["synthetic_refund_event"]),
             ("partialRefunds","voucherResearch.partialRefunds",cfg["partialRefunds"]))
    for stream,table,raw in streams:
        for item in scoped(raw,sid,ids,"orderId"):
            require(item["id"] not in seen,"DUPLICATE_REFUND")
            seen.add(item["id"])
            payment=paid.get(item["orderId"])
            require(payment is not None and payment["paySuccessTime"],"REFUND_WITHOUT_ORIGINAL_PAYMENT")
            require(item["status"]=="SYNTH_COMPLETED" and
                    when(payment["paySuccessTime"])<=when(item["eventAt"])<when(coverage["observedThrough"]),
                    "REFUND_TIME_OR_STATUS_INVALID")
            amount=integer(item["amountCents"])
            require(amount>0,"REFUND_AMOUNT_INVALID")
            require((amount==integer(payment["amount"]) if stream=="fullRefunds" else amount<integer(payment["amount"])),
                    "REFUND_EXCEEDS_PAID" if amount>integer(payment["amount"]) else "REFUND_STREAM_MISMATCH")
            refunds[item["orderId"]].append({"refundId":item["id"],"refundAt":item["eventAt"],"amountCents":amount,
                "refundStatus":item["status"],"stream":stream,"source":source(table,item)})
    out={}
    for period,window in stamps.items():
        rows=[]
        for oid,order in orders.items():
            if not in_window(order["createTime"],window):
                continue
            payment=paid.get(oid)
            require(payment is not None,"MISSING_PAYMENT")
            if not payment["paySuccessTime"]:
                require(not order.get("payTime") and oid not in checkout and oid not in used,"PAYMENT_STATE_MISMATCH")
                continue
            require(in_window(payment["paySuccessTime"],window) and
                    when(order["createTime"])<=when(payment["paySuccessTime"]) and
                    order["payTime"]==payment["paySuccessTime"],"WINDOW_PAYMENT_MISMATCH")
            line=checkout.get(oid)
            require(line is not None and details.get(oid),"CHECKOUT_SOURCE_MISSING")
            gross=sum(integer(item["price"])*integer(item["num"]) for item in details[oid])
            discount=integer(line["actualDiscountCents"])
            amount=integer(payment["amount"])
            require(integer(line["grossBeforeDiscountCents"])==gross and gross>0 and 0<=discount<=gross
                    and gross-discount==amount==integer(order["totalFee"]),"CHECKOUT_DISCOUNT_MISMATCH")
            claim=used.get(oid)
            require((claim["id"] if claim else None)==order.get("voucherId"),"REDEMPTION_ORDER_MISMATCH")
            if claim:
                voucher=vouchers[claim["voucherId"]]
                require(when(claim["receiveTime"])<=when(claim["useTime"])<=when(payment["paySuccessTime"])
                        and in_window(claim["useTime"],window) and 0<discount<=integer(voucher["actualValue"]),
                        "REDEMPTION_EVIDENCE_INVALID")
            else:
                require(discount==0,"DISCOUNT_WITHOUT_REDEMPTION")
            applied=sorted(refunds.get(oid,()),key=lambda item:item["refundId"])
            total=sum(item["amountCents"] for item in applied)
            require(total<=amount,"REFUND_EXCEEDS_PAID")
            refs=[source("orders",order),source("pay_order",payment),source("voucherResearch.checkout",line),
                  *(source("order_detail",item) for item in details[oid])]
            if claim:
                refs.extend((source("user_voucher",claim),source("voucher",voucher),source("voucherResearch.issued",issued_claim[claim["id"]])))
            rows.append({"orderId":oid,"voucherId":claim["voucherId"] if claim else None,
                         "redemptionId":claim["id"] if claim else None,"paidAt":payment["paySuccessTime"],
                         "grossBeforeDiscountCents":gross,"actualDiscountCents":discount,"paidAmountCents":amount,
                         "refundAmountCents":total,"refunds":applied,"sourceEvidenceRefs":refs})
        window_details={"orders":sorted(rows,key=lambda item:item["orderId"]),
            "issues":[source("voucherResearch.issued",v) for v in sorted(issues.values(),key=lambda v:v["id"]) if in_window(v["issuedAt"],window)],
            "claims":[source("user_voucher",v) for v in sorted(claims.values(),key=lambda v:v["id"]) if in_window(v["receiveTime"],window)]}
        out[period]={**window_details,"metrics":summarize(window_details)}
    return out,source("voucherResearch.coverage",dict(coverage,id=sid))


def digests(windows):
    return {
        "voucherLedgerHash":hashed({p:[w["issues"],w["claims"],
            [[r["orderId"],r["redemptionId"],r["actualDiscountCents"]] for r in w["orders"]]] for p,w in windows.items()}),
        "paidLedgerHash":hashed({p:[{k:v for k,v in r.items() if k not in ("refunds","refundAmountCents")}
            for r in w["orders"]] for p,w in windows.items()}),
        "refundLedgerHash":hashed({p:[r["refunds"] for r in w["orders"]] for p,w in windows.items()}),
    }


def build(ds,binding):
    base={"contractVersion":CONTRACT,**binding,"timezone":"Asia/Shanghai"}
    try:
        windows,coverage=collect(ds,binding)
        value={**base,"reconciliationStatus":"RECONCILED","issues":[],"windows":windows,
               "evidenceRefs":[coverage],**digests(windows)}
    except (ValueError,KeyError,TypeError,OverflowError) as error:
        reason=str(error)
        value={**base,"reconciliationStatus":"NEEDS_RECONCILIATION",
               "issues":[reason if reason.isidentifier() and reason.isupper() else "INCOMPLETE_SOURCE_ROW"],
               "windows":None,"evidenceRefs":[],**{k:None for k in ("voucherLedgerHash","paidLedgerHash","refundLedgerHash")}}
    return {**value,"ledgerHash":hashed(value)}


def verify(ledger,binding):
    body={k:v for k,v in ledger.items() if k!="ledgerHash"}
    require(hashed(body)==ledger.get("ledgerHash"),"VOUCHER_LEDGER_DIGEST_MISMATCH")
    require(ledger.get("contractVersion")==CONTRACT and ledger.get("timezone")=="Asia/Shanghai"
            and all(ledger.get(k)==v for k,v in binding.items()),"VOUCHER_LEDGER_BINDING_MISMATCH")
    windows=ledger["windows"]
    if ledger["reconciliationStatus"]=="NEEDS_RECONCILIATION":
        require(windows is None and bool(ledger["issues"]),"VOUCHER_LEDGER_STATUS_MISMATCH")
        return
    require(ledger["reconciliationStatus"]=="RECONCILED" and not ledger["issues"] and set(windows)==set(PERIODS),
            "VOUCHER_LEDGER_STATUS_MISMATCH")
    require(all(ledger[k]==v for k,v in digests(windows).items()),"VOUCHER_LEDGER_COMPONENT_MISMATCH")
    for window in windows.values():
        require(window["metrics"]==summarize(window),"VOUCHER_LEDGER_TOTAL_MISMATCH")


def binding(manifest,sid):
    src=manifest["source"]
    return {**{field:manifest[field] for field in ("taskId","runId","generationId","fence")},
            "shopId":sid,"datasetHash":src["datasetHash"],
            "previousWindow":[src["previousWindowStart"],src["previousWindowEnd"]],
            "currentWindow":[src["windowStart"],src["windowEnd"]]}


def verify_projection(value):
    manifest=value["manifest"]
    ledgers=value[KEY]
    require([l["shopId"] for l in ledgers]==manifest["shopIds"],"VOUCHER_LEDGER_SHOPS_MISMATCH")
    for ledger,row in zip(ledgers,value["stores"]):
        verify(ledger,binding(manifest,row["shopId"]))
        if ledger["reconciliationStatus"]!="RECONCILED":
            continue
        metrics=row["wp10Metrics"]
        require(metrics is not None and metrics["quality"]["status"]!="BLOCKED","VOUCHER_LEGACY_SOURCE_UNVERIFIED")
        mapping={"paidOrderCount":"paidOrderCount","succeededPaymentCents":"paidAmountCents",
                 "discountExposureCents":"actualDiscountCents","refundAmountCents":"legacyFullRefundCents"}
        for period in PERIODS:
            for old,new in mapping.items():
                require(metrics["periods"][period][old]["value"]==ledger["windows"][period]["metrics"][new],
                        "VOUCHER_FROZEN_COHORT_MISMATCH")
