"""WP15 synthetic catalogue and line allocation over frozen WP7 operating facts."""

from datetime import date, timedelta
from uuid import UUID

from business_signals import MINIMUM_PAID
from merchant_contribution_ledger import allocate, amount, digest, require, timestamp
from synthetic_contribution_ledger_builder import CONTRACT, DATASET, SCOPE, feed_hashes
from voucher_cost_ledger import build as operating_ledger, source as operating_reference


POLICY = "synthetic-order-line-allocation.v1"
LABEL = "SYNTHETIC_LINE_ALLOCATION"
REFUND_POLICY = "LARGEST_REMAINDER_V1"
WINDOW_NAMES = ("previous", "current")
COST_SOURCE = "SYNTHETIC_COST_LEDGER"
COST_BY_SLOT = (36, 55, 82, 103)
ORDER_FEES = {"commission": 45, "paymentFee": 12, "fulfillment": 95, "other": 7}


def _hex(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _shop(value):
    key = str(value)
    require(key.isascii() and key.isdecimal() and str(int(key)) == key and int(key) > 0, "LINE_SHOP_INVALID")
    return key


def _runtime(task, run, created):
    try:
        require(all(str(UUID(value)) == value for value in (task, run)), "LINE_RUN_INVALID")
    except (TypeError, ValueError, AttributeError):
        raise ValueError("LINE_RUN_INVALID") from None
    timestamp(created)


def _event(order, shop, suffix, **fields):
    return {"id": f"{order}-{suffix}", "orderId": order, "shopId": shop, **fields}


def _catalog(dataset, shop):
    products = [
        {"datasetId": dataset, "shopId": shop, "productId": f"{shop}-SKU-{slot}", "scope": SCOPE, "label": LABEL}
        for slot in ("A", "B", "C", "D")
    ]
    as_cost = {"source": COST_SOURCE}
    costs = [
        {**row, **as_cost, "costId": f"{dataset}:cost:{row['productId']}", "unitCOGS": unit}
        for row,unit in zip(products, COST_BY_SLOT)
    ]
    # An omitted master cost for one SKU affects every order using that SKU.
    # Coverage stays explicit even when some other SKU costs are available.
    if shop == "708":
        costs.pop()
    return products,costs


def _lines(row, shop, catalog, costs):
    order = str(row["orderId"])
    gross = amount(row["grossBeforeDiscountCents"])
    rotation = int(order)
    count = 2 + rotation % 3
    require(gross >= count, "LINE_GROSS_UNREPRESENTABLE")
    chosen = [catalog[(rotation+i) % len(catalog)] for i in range(count)]
    base = gross // count
    # The first line's quantity is one and absorbs cents the later lines
    # cannot hold without changing their chosen quantity.
    quantities = [1]+[min(2+((rotation+i) % 2), base) for i in range(1,count)]
    unit_prices = [0]+[base//quantity for quantity in quantities[1:]]
    unit_prices[0] = gross-sum(quantities[i]*unit_prices[i] for i in range(1,count))
    cost_by_sku = {cost["productId"]: cost for cost in costs}
    result = []
    for i,(product,quantity,unit_price) in enumerate(zip(chosen,quantities,unit_prices),start=1):
        sku = product["productId"]
        cost = cost_by_sku.get(sku)
        line = {"lineId": f"{order}-line-{i}", "orderId": order, "shopId": shop, "productId": sku,
                "quantity": quantity, "unitGross": unit_price, "lineGross": quantity*unit_price,
                "unitCOGS": cost["unitCOGS"] if cost else None, "costSource": COST_SOURCE if cost else None,
                "allocationPolicyVersion": POLICY}
        if cost:
            line["cost"] = _event(order,shop,f"cost-{i}",productId=sku,unitCOGS=cost["unitCOGS"],
                                  source=COST_SOURCE,costId=cost["costId"],datasetId=cost["datasetId"])
        result.append(line)
    require(sum(line["lineGross"] for line in result) == gross, "LINE_GROSS_MISMATCH")
    return result


def allocate_refunds(order, shop, payment_id, paid, platform_by_sku, refunds):
    """Carry exact source refunds into the WP11 per-line basis-point contract."""
    require(set(paid)==set(platform_by_sku), "LINE_REFUND_SCOPE_INVALID")
    require(all(type(value) is int and value >= 0 for value in (*paid.values(), *platform_by_sku.values())),
            "LINE_REFUND_AMOUNT_INVALID")
    by_id = set()
    cumulative = dict.fromkeys(paid,0)
    previous_bps = dict.fromkeys(paid,0)
    result = []
    for packet in sorted(refunds,key=lambda row:(timestamp(row["refundAt"]),row["refundId"])):
        original=packet["refundId"]
        require(type(original) is int and original>0 and original not in by_id, "DUPLICATE_SOURCE_REFUND")
        by_id.add(original)
        refundable={sku:paid[sku]-cumulative[sku] for sku in paid}
        total=amount(packet["amountCents"])
        require(0<total<=sum(refundable.values()), "REFUND_EXCEEDS_REMAINING")
        for sku,value in sorted(allocate(total,refundable).items()):
            if not value:
                continue
            require(paid[sku]>0 and 0<value<=refundable[sku], "REFUND_EXCEEDS_REMAINING")
            cumulative[sku]+=value
            ratio=(10000*cumulative[sku]+paid[sku]-1)//paid[sku]
            prior=previous_bps[sku]
            require(prior<ratio<=10000 and paid[sku]*ratio//10000==cumulative[sku], "WP11_REFUND_UNREPRESENTABLE")
            reversal=platform_by_sku[sku]*ratio//10000-platform_by_sku[sku]*prior//10000
            previous_bps[sku]=ratio
            suffix=f"refund-{original:020d}-{sku}"
            result.append(_event(order,shop,suffix,paymentId=payment_id,productId=sku,status="SETTLED",
                at=packet["refundAt"],shareBps=ratio-prior,amount=value,subsidyReversal=reversal,
                reversalId=f"{order}-reversal-{original:020d}-{sku}" if reversal else None,
                sourceRefundId=original,sourceRefundEvidence=packet.get("source")))
    return result


def _order(row, shop, products, costs):
    oid=str(row["orderId"])
    lines=_lines(row,shop,products,costs)
    paid_at=row["paidAt"]
    discount=amount(row["actualDiscountCents"])
    payment=_event(oid,shop,"payment",status="SUCCEEDED",at=paid_at,amount=amount(row["paidAmountCents"]))
    require(sum(line["lineGross"] for line in lines)==payment["amount"]+discount, "ORDER_SETTLEMENT_MISMATCH")
    voucher=None
    merchant=discount*3//4
    if discount:
        platform=discount-merchant
        voucher=_event(oid,shop,"coupon",state="SETTLED",voucherId=str(row["voucherId"]),actualDiscount=discount,
            settlement=_event(oid,shop,"settlement",redemptionId=f"{oid}-coupon",merchant=merchant,platform=platform,
                              at=paid_at,source="SYNTHETIC_PROMOTION_SETTLEMENT"))
    gross_by_sku={line["productId"]:line["lineGross"] for line in lines}
    discounts=allocate(discount,gross_by_sku)
    merchant_by_sku=allocate(merchant,discounts)
    paid={sku:gross_by_sku[sku]-discounts[sku] for sku in gross_by_sku}
    platform_by_sku={sku:discounts[sku]-merchant_by_sku[sku] for sku in gross_by_sku}
    refunds=allocate_refunds(oid,shop,payment["id"],paid,platform_by_sku,row["refunds"])
    by_sku={line["productId"]:line["lineId"] for line in lines}
    refunds=[{**item,"lineId":by_sku[item["productId"]]} for item in refunds]
    require(sum(refund["amount"] for refund in refunds)==row["refundAmountCents"], "ORDER_REFUND_TOTAL_MISMATCH")
    return {"orderId": oid,"shopId": shop,"currency": "CNY","unit": "CENT","lines": lines,"voucher": voucher,
            "payment": payment,"fees": _event(oid,shop,"scenario-fees",**ORDER_FEES),"refunds": refunds,"returns": [],
            "operatingEvidenceRefs": row["sourceEvidenceRefs"]}


def _source(task, run, shop, created, operating, original, coverage):
    _runtime(task,run,created)
    require(_hex(original) and _hex(operating.get("datasetHash")), "OPERATING_DATASET_HASH_INVALID")
    require(operating.get("reconciliationStatus")=="RECONCILED", "OPERATING_LEDGER_NOT_RECONCILED")
    require(operating["shopId"]==shop and coverage["shopId"]==int(shop), "OPERATING_LEDGER_BINDING")
    require(operating_reference("voucherResearch.coverage",{**coverage,"id":int(shop)}) in operating["evidenceRefs"],
            "OPERATING_COVERAGE_BINDING")
    windows=[operating["previousWindow"],operating["currentWindow"]]
    require(coverage["start"]==windows[0][0] and coverage["end"]==windows[1][1], "OPERATING_WINDOW_MISMATCH")
    dataset_id=f"wp14:{task}:{run}:{shop}"
    products,costs=_catalog(dataset_id,shop)
    orders=[_order(row,shop,products,costs) for window in WINDOW_NAMES for row in operating["windows"][window]["orders"]]
    require(bool(orders) and len({line["productId"] for row in orders for line in row["lines"]})>=3,
            "LINE_PRODUCT_COVERAGE_INSUFFICIENT")
    require(len({row["orderId"] for row in orders})==len(orders),"DUPLICATE_ORDER")
    bindings={"scope":SCOPE,"taskId":task,"runId":run,"shopId":shop}
    refund_allocations=[{"orderId":row["orderId"],"refunds":row["refunds"]} for row in orders]
    evidence={**bindings,"label":LABEL,"allocationPolicyVersion":POLICY,"refundAllocationPolicy":REFUND_POLICY,
              "productCatalog":products,"skuCosts":costs,"coverage":coverage,"originalWp7DatasetHash":original,
              "operatingDatasetHash":operating["datasetHash"],"lineAllocations":[row["lines"] for row in orders],
              "refundAllocationHash":digest(refund_allocations),"syntheticFees":ORDER_FEES,
              "emptyReturnsPolicy":"NO_INVENTORY_RETURN_EVENTS_IN_FIXTURE"}
    dataset={**bindings,"datasetVersion":DATASET,"orders":orders,"lineAllocation":evidence}
    manifest={**bindings,"datasetId":dataset_id,"datasetHash":digest(dataset),
              "operatingDatasetHash":operating["datasetHash"],**feed_hashes(dataset),"observedWindow":windows,
              "observedThrough":coverage["observedThrough"],"sourceCreatedAt":created,"contractVersion":CONTRACT,
              "lineAllocationHash":digest(evidence),"allocationPolicyVersion":POLICY,
              "originalWp7DatasetHash":original,"productCatalogHash":digest(products),"skuCostHash":digest(costs),
              "refundAllocationHash":evidence["refundAllocationHash"]}
    return {"manifest":manifest,"dataset":dataset}


def build_source(raw, task, run, shop, created):
    """Build from the already reconciled WP7 rows at intake, before Worker execution."""
    shop=_shop(shop)
    meta=raw["meta"]
    if "wp7DatasetHashes" in meta:
        original=meta["wp7DatasetHashes"][shop]
    else:
        original=meta["datasetHash"]
    rows=[row for row in raw["configuration"]["voucherResearch"]["coverage"] if str(row["shopId"])==shop]
    require(len(rows)==1, "SOURCE_COVERAGE_MISSING")
    coverage=rows[0]
    midpoint=(date.fromisoformat(coverage["start"])+timedelta(days=7)).isoformat()
    proof=operating_ledger(raw,{"shopId":shop,"datasetHash":meta["datasetHash"],
                               "previousWindow":[coverage["start"],midpoint],"currentWindow":[midpoint,coverage["end"]]})
    return _source(task,run,shop,created,proof,original,coverage)


def validate_source(supplied, proof):
    """Reconstruct the deterministic allocation and bind it to the immutable WP7 proof."""
    try:
        manifest=supplied["manifest"]
        data=supplied["dataset"]
        allocation=data["lineAllocation"]
        expected=_source(manifest["taskId"],manifest["runId"],_shop(manifest["shopId"]),manifest["sourceCreatedAt"],
                         proof,allocation["originalWp7DatasetHash"],allocation["coverage"])
        require(digest(data)==expected["manifest"]["datasetHash"], "LINE_SOURCE_DIGEST_MISMATCH")
        require(digest({key:manifest[key] for key in expected["manifest"]})==digest(expected["manifest"]),
                "LINE_SOURCE_BINDING_MISMATCH")
    except (KeyError,TypeError,AttributeError,UnicodeError) as exc:
        raise ValueError("LINE_SOURCE_INVALID") from exc


def sample_status(proof):
    require(proof.get("reconciliationStatus")=="RECONCILED", "OPERATING_LEDGER_NOT_RECONCILED")
    counts=[]
    for name in WINDOW_NAMES:
        window=proof["windows"][name]
        actual=len(window["orders"])
        declared=window["metrics"]["paidOrderCount"]
        require(type(declared) is int and actual==declared, "ORDER_SAMPLE_COUNT_MISMATCH")
        counts.append(actual)
    return "NEEDS_EVIDENCE" if min(counts)<MINIMUM_PAID else "ELIGIBLE"
