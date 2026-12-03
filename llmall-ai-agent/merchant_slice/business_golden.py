"""Pre-registered synthetic row sets and independent expected findings for NEXT51."""
from datetime import date, timedelta

SHOP_IDS = ("101", "202", "303")
QUESTION = "分析最近七天三家门店经营概况"
GOLD = {
    "B1": [(0,"COUPON_GAP")],
    "B2": [(1,"LOW_ORDERS_PER_VIEW")],
    "B3": [(2,"REVIEW_SIGNAL")],
    "B4": [],
    "B5": [(0,"COUPON_GAP"),(1,"LOW_ORDERS_PER_VIEW"),(2,"REVIEW_SIGNAL")],
    "B6": [],
}
ACTIONS = {
    "COUPON_GAP":"券批次", "LOW_ORDERS_PER_VIEW":"订单确认明细", "REVIEW_SIGNAL":"样本代表性",
}
FINDING_METRICS = {
    "COUPON_GAP":("coupon_claimed","coupon_used"),
    "LOW_ORDERS_PER_VIEW":("pv_7d","trade_paid_orders"),
    "REVIEW_SIGNAL":("review_samples",),
}
FIELDS = {
    "shop": ("pv_7d","uv_daily_sum","uv_period"),
    "trade": ("orders_created","trade_paid_orders","trade_confirmed_cents","verified_vouchers","exact_paid_orders"),
    "promotion": ("coupon_claimed","coupon_used","active_coupon_types"),
    "content": ("review_count","review_samples"),
}


def fixture(case, end, ids=SHOP_IDS, *, normalize=False):
    start = end - timedelta(days=7)
    days = [(start+timedelta(days=n)).isoformat() for n in range(7)]
    stores = {}
    for index, shop in enumerate(ids):
        coupon = case in ("B1","B5") and index==0 and not normalize
        traffic = case in ("B2","B5") and index==1
        review = case in ("B3","B5") and index==2
        sparse = case=="B4" and index==0
        incomplete = case=="B4" and index==1
        pv = 630 if traffic else 210
        order_count = 2 if sparse else 14
        claims, used = (84,7) if coupon else (28,14)
        stores[shop] = {
            "merchant_id":18,
            "shop_id":shop,
            "traffic_daily":[{"day":day,"pv":pv//7} for day in (days[:-1] if incomplete else days)],
            "orders":[{"order_id":f"{shop}-o{i}", "day":days[i%7], "payment_confirmed":True,"amount_fen":1000}
                      for i in range(order_count)],
            "coupons":[{"claim_id":f"{shop}-c{i}","receive_day":days[i%7],"use_day":days[i%7] if i<used else None}
                       for i in range(claims)] if not (sparse or incomplete) else None,
            "reviews":[{"review_id":f"{shop}-r{i}","day":days[i%7],"category":tag}
                       for i,tag in enumerate(("等候","服务","其他反馈") if review else ("服务","其他反馈","服务"))]
                       if not (sparse or incomplete) else None,
        }
    return {"synthetic":True,"scenario":case,"start":str(start),"end":str(end),"shops":stores,
            "outside_shop":{"merchant_id":19,"shop_id":"909","sentinel":"OTHER_TENANT_MUST_NOT_APPEAR"}}


def domain_metrics(source, shop):
    row = source["shops"][shop]
    complete = len(row["traffic_daily"])==7
    paid = [order for order in row["orders"] if order["payment_confirmed"]]
    claims,reviews = row["coupons"],row["reviews"]
    values = {"pv_7d":sum(n["pv"] for n in row["traffic_daily"]), "orders_created":len(row["orders"]),
              "trade_paid_orders":len(paid),"trade_confirmed_cents":sum(order["amount_fen"] for order in paid),
              "coupon_claimed":len(claims) if claims is not None else None,
              "coupon_used":sum(c["use_day"] is not None for c in claims) if claims is not None else None,
              "active_coupon_types":1 if claims else None,"review_count":len(reviews) if reviews is not None else None}
    # Confirmation-only counts and amounts are partial on the two sparse/incomplete fixture stores.
    partial = {"pv_7d","trade_paid_orders","trade_confirmed_cents"} if not complete else (
              {"trade_paid_orders","trade_confirmed_cents"} if len(paid)<3 else set())
    result = {}
    for domain,fields in FIELDS.items():
        result[domain]=[]
        for metric in fields:
            value=values.get(metric)
            note="合成明细汇总"
            status="PARTIAL" if metric in partial else "AVAILABLE" if value is not None else "UNAVAILABLE"
            if metric=="review_samples" and reviews:
                status="AVAILABLE"
                note="、".join(r["category"] for r in reviews)
            if status=="UNAVAILABLE":
                note="合成来源不可用"
            if status=="PARTIAL":
                note="合成来源未覆盖完整周期或订单样本不足"
            result[domain].append(dict(source=f"llmall-{domain}-service",metric=metric,status=status,value=value,
                 unit="TEXT" if metric=="review_samples" else "CNY_FEN" if metric.endswith("_cents") else "COUNT",note=note))
    return result


def assert_gold(report, source, expected=None):
    expected = GOLD[source["scenario"]] if expected is None else expected
    ids = tuple(source["shops"])
    assert (report["start"],report["end"])==(source["start"],source["end"])
    assert [shop["shop_id"] for shop in report["shops"]]==list(ids)
    assert {(item["shop_id"],item["kind"]) for item in report["findings"]}=={(ids[i],kind) for i,kind in expected}
    assert len(report["findings"])==len(expected)
    rows={}
    for shop in report["shops"]:
        shop_id=shop["shop_id"]
        assert (shop["start"],shop["end"])==(source["start"],source["end"])
        metrics={row["metric"]:row for group in domain_metrics(source,shop_id).values() for row in group}
        for row in shop["items"]:
            assert row["shop_id"]==shop_id and row["id"] not in rows
            if row["metric"] in metrics:
                assert all(row[key]==value for key,value in metrics[row["metric"]].items())
            rows[row["id"]]=row
    for finding in report["findings"]:
        assert ACTIONS[finding["kind"]] in finding["action"]
        assert any(label in finding["possible_cause"] for label in ("可能","证据不足","核查方向"))
        assert finding["evidence_ids"] and all(rows[ref]["shop_id"]==finding["shop_id"] and rows[ref]["status"]=="AVAILABLE"
                                               for ref in finding["evidence_ids"])
        assert tuple(rows[ref]["metric"] for ref in finding["evidence_ids"])==FINDING_METRICS[finding["kind"]]
        assert not any(term in finding["action"] for term in ("ROI","预计收益","转化率提升"))
    if source["scenario"]=="B4":
        assert any(w["status"]=="PARTIAL" and w["metric"]=="pv_7d" for w in report["coverage_warnings"])
        assert any(w["status"]=="UNAVAILABLE" and w["metric"]=="coupon_claimed" for w in report["coverage_warnings"])
    assert any("未执行任何业务动作" in text for text in report["limitations"])
    assert "OTHER_TENANT_MUST_NOT_APPEAR" not in str(report)
