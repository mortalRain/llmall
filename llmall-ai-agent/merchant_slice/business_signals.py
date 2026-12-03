"""Published dual-window signals. This layer only restricts existing proposal policy."""
from collections import Counter
import re
from uuid import UUID

from marketing_projection import hashed

CONTRACT = "business-signal-contract.v1"
GUARD_CONTRACT = "proposal-eligibility-contract.v1"
CALCULATION = "wp55-dual-window.v1"
KEY = "businessSignals"
MINIMUM_PAID = 30
HEX = re.compile(r"[0-9a-f]{64}")

REQUIRED = {
    "INSUFFICIENT_EVIDENCE": ("paidOrderCount",),
    "EXCESSIVE_DISCOUNT_COST": ("discountExposureCents", "succeededPaymentCents",
                                "refundAmountCents", "netReceiptsCents"),
    "TRAFFIC_UP_NET_RECEIPTS_DOWN": ("pv", "netReceiptsCents", "refundAmountCents", "discountExposureCents"),
    "PAYMENT_CONVERSION_DECLINE": ("createdOrderCount", "paidOrderCount"),
    "OLD_CUSTOMER_REPEAT_DECLINE": ("repeatPurchaseRate",),
    "STABLE_OPERATIONS": ("createdOrderCount", "paidOrderCount", "pv", "netReceiptsCents",
                          "discountExposureCents", "refundRate"),
}
PRIORITY = tuple(REQUIRED)
SEVERITY = dict(zip(PRIORITY, ("BLOCK", "HIGH", "HIGH", "REVIEW", "REVIEW", "INFO")))
CORE = tuple(sorted({key for metrics in REQUIRED.values() for key in metrics}))
PERIODS = ("previous", "current")

ADVICE = {
    "PAYMENT_CONVERSION_DECLINE": "PAYMENT_FUNNEL_REVIEW",
    "EXCESSIVE_DISCOUNT_COST": "DISCOUNT_COST_REVIEW",
    "OLD_CUSTOMER_REPEAT_DECLINE": "REPURCHASE_REVIEW",
    "TRAFFIC_UP_NET_RECEIPTS_DOWN": "NET_RECEIPTS_REVIEW",
    "STABLE_OPERATIONS": "NO_PROPOSAL",
    "INSUFFICIENT_EVIDENCE": "COLLECT_EVIDENCE",
}


def review_advice(record):
    if not record["signals"]:
        return None
    primary = record["signals"][0]
    return {"signalCode": primary["signalCode"], "action": ADVICE[primary["signalCode"]],
            "severity": primary["severity"], "evidenceRefs": primary["evidenceRefs"],
            "scope": "SIMULATION_ONLY", "forecastStatus": "UNVERIFIED"}



def bps(part, total):
    return part * 10000 // total if total else None


def _require(ok):
    if not ok:
        raise ValueError("BUSINESS_SIGNAL_BINDING_MISMATCH")


def _fact(bundle, binding, period, name):
    entry = bundle["periods"][period][name]
    ref = entry["evidenceRef"]
    proof = bundle["proofs"].get(ref)
    window = binding[period + "Window"]
    _require(type(proof) is dict and hashed(proof) == ref
             and all(proof.get(k) == binding[k] for k in ("shopId", "datasetHash"))
             and proof["period"] == period and proof["metricId"] == name
             and [proof["windowStart"], proof["windowEnd"]] == window
             and proof["valueHash"] == hashed(entry["value"]))
    return entry


def _metric_values(bundle, binding):
    data = [{name: _fact(bundle, binding, period, name) for name in CORE} for period in PERIODS]
    if not all(entry["status"] == "AVAILABLE" and entry["value"] is not None
               for window in data for entry in window.values()):
        return None
    result = [{key: value["value"] for key, value in window.items()} for window in data]
    for row in result:
        if not all(type(row[key]) is int and row[key] >= 0
                   for key in CORE if key not in ("repeatPurchaseRate", "refundRate", "netReceiptsCents")):
            return None
        if (type(row["netReceiptsCents"]) is not int
                or not 0 < row["createdOrderCount"] or row["paidOrderCount"] > row["createdOrderCount"]
                or row["netReceiptsCents"] != row["succeededPaymentCents"] - row["refundAmountCents"]):
            return None
    return result


def _cohort(data, binding):
    """Calculate stable synthetic identity cohorts during first-run publication only."""
    tables = data["records"]
    shop = int(binding["shopId"])
    past_start, past_end = binding["previousWindow"]
    current_start, current_end = binding["currentWindow"]
    history_start = data["meta"]["windowStart"]
    coverage = [row for row in tables["synthetic_source_coverage"]
                if row["shopId"] == shop and row["source"] == "orders"]
    users = {row["id"] for row in tables["synthetic_user"] if row["shopId"] == shop}
    if (len(coverage) != 1 or coverage[0]["missingDates"] or not users or not history_start < past_start
            or coverage[0]["windowStart"] > history_start or coverage[0]["windowEnd"] < current_end):
        return None
    payments = {row["bizOrderNo"]: row for row in tables["pay_order"]
                if row["shopId"] == shop and row["paySuccessTime"]}
    cohort = set()
    counts = {p: Counter() for p in PERIODS}
    witness = {p: [] for p in ("history", *PERIODS)}
    for order in tables["orders"]:
        if order["shopId"] != shop or order["id"] not in payments:
            continue
        stamp = order["createTime"][:10]
        identifier = order["userId"]
        if identifier not in users or payments[order["id"]]["bizUserId"] != identifier:
            return None
        if history_start <= stamp < past_start:
            cohort.add(identifier)
            witness["history"].append(order["id"])
        elif past_start <= stamp < past_end:
            counts["previous"][identifier] += 1
            witness["previous"].append(order["id"])
        elif current_start <= stamp < current_end:
            counts["current"][identifier] += 1
            witness["current"].append(order["id"])
    if not cohort:
        return None
    evidence = {"binding": binding, "historyWindow": [history_start, past_start],
                "sourceRecordSetSha256": {k: hashed(sorted(v)) for k, v in witness.items()},
                "sourceRecordCounts": {k: len(v) for k, v in witness.items()},
                "knownOldCustomerCount": len(cohort),
                "windows": {period: {"activeOldCustomers": sum(hist[u] > 0 for u in cohort),
                                      "repeatOldCustomers": sum(hist[u] >= 2 for u in cohort)}
                            for period, hist in counts.items()}}
    return {"proof": evidence, "evidenceRef": hashed(evidence)}


def _refs(bundle, binding, code, cohort):
    refs = []
    if bundle is not None:
        for name in REQUIRED[code]:
            for period in PERIODS:
                entry = _fact(bundle, binding, period, name)
                if entry["status"] == "AVAILABLE" and entry["value"] is not None:
                    refs.append(entry["evidenceRef"])
    if code == "OLD_CUSTOMER_REPEAT_DECLINE" and cohort:
        refs.append(cohort["evidenceRef"])
    return refs


def generate(data, manifest, shop_id, metrics, diagnosis):
    binding = _binding(manifest, shop_id)
    values = _metric_values(metrics, binding) if metrics is not None else None
    counts = None if values is None else [row["paidOrderCount"] for row in values]
    blocked = (not diagnosis or metrics["quality"]["status"] == "BLOCKED"
               or diagnosis["evidenceStatus"] == "BLOCKED"
               or values is None)
    codes = []
    comparisons = None
    cohort = None
    risk = sorted(set(diagnosis["riskCodes"]) & {"HIGH_REFUND_RATE", "REFUND_RATE_INCREASE"}) if diagnosis else []
    if blocked or min(counts) < MINIMUM_PAID:
        codes.append("INSUFFICIENT_EVIDENCE")
    else:
        a, b = values
        conversion = [bps(win["paidOrderCount"], win["createdOrderCount"]) for win in values]
        exposure = [bps(win["discountExposureCents"], win["discountExposureCents"] + win["succeededPaymentCents"])
                    for win in values]
        comparisons = {"paymentConversionBps": conversion, "paidDiscountExposureBps": exposure}
        if any(x is None for x in exposure):
            codes.append("INSUFFICIENT_EVIDENCE")
            blocked = True
        else:
            if exposure[1] > 400 and exposure[1] - exposure[0] >= 300:
                codes.append("EXCESSIVE_DISCOUNT_COST")
            if a["pv"] > 0 and b["pv"] * 100 > a["pv"] * 120 and b["netReceiptsCents"] < a["netReceiptsCents"]:
                codes.append("TRAFFIC_UP_NET_RECEIPTS_DOWN")
            if conversion[0] - conversion[1] >= 1500:
                codes.append("PAYMENT_CONVERSION_DECLINE")
            cohort = _cohort(data, binding)
            if cohort is not None:
                before, after = (cohort["proof"]["windows"][p] for p in PERIODS)
                if (after["repeatOldCustomers"] < before["repeatOldCustomers"]
                        and after["activeOldCustomers"] < before["activeOldCustomers"]):
                    codes.append("OLD_CUSTOMER_REPEAT_DECLINE")
            stable = all(abs(b[name] - a[name]) * 10 <= abs(a[name]) for name in
                         ("createdOrderCount", "paidOrderCount", "pv", "netReceiptsCents", "discountExposureCents"))
            if (not codes and not risk and stable and diagnosis["primarySegment"] == "STABLE"
                    and "REPURCHASE_RATE_DECLINE" not in diagnosis["secondaryProblems"]):
                codes.append("STABLE_OPERATIONS")
    result = {"binding": binding, "comparisons": comparisons, "cohort": cohort,
              "cohortStatus": "VERIFIED_SYNTHETIC_COHORT" if cohort else "INSUFFICIENT_COHORT_EVIDENCE",
              "openRisks": risk, "dataStatus": "DATA_REPAIR" if blocked else "COMPLETE",
              "signals": [{"signalCode": code, "severity": SEVERITY[code], "evidenceRefs": _refs(metrics, binding, code, cohort)}
                          for code in PRIORITY if code in codes]}
    return {**result, "signalSetHash": hashed(result)}


def _binding(manifest, sid):
    source = manifest["source"]
    return {k: manifest[k] for k in ("taskId", "runId", "generationId", "fence")} | {
        "shopId": sid, "datasetHash": source["datasetHash"], "contractVersion": CONTRACT,
        "calculationVersion": CALCULATION,
        "previousWindow": [source["previousWindowStart"], source["previousWindowEnd"]],
        "currentWindow": [source["windowStart"], source["windowEnd"]],
    }


def published(manifest, stores):
    body = {"contractVersion": CONTRACT, "calculationVersion": CALCULATION, "stores": stores}
    _require([entry["binding"]["shopId"] for entry in stores] == manifest["shopIds"])
    return {**body, "signalPublicationHash": hashed(body)}


def validate_projection(projection):
    value = projection[KEY]
    manifest = projection["manifest"]
    _require(type(value) is dict and set(value) == {"contractVersion", "calculationVersion", "stores",
              "signalPublicationHash"} and value["contractVersion"] == CONTRACT
             and value["calculationVersion"] == CALCULATION)
    _require(published(manifest, value["stores"]) == value)
    for row, stored in zip(projection["stores"], value["stores"]):
        binding = _binding(manifest, row["shopId"])
        _require(stored["binding"] == binding
                 and hashed({k:v for k,v in stored.items() if k != "signalSetHash"}) == stored["signalSetHash"])
        cohort = stored["cohort"]
        if cohort:
            proof = cohort["proof"]
            _require(proof["binding"] == binding and hashed(proof) == cohort["evidenceRef"]
                     and proof["historyWindow"][0] < proof["historyWindow"][1] == binding["previousWindow"][0]
                     and set(proof["windows"]) == set(PERIODS)
                     and type(proof["knownOldCustomerCount"]) is int and proof["knownOldCustomerCount"] > 0)
            for record in proof["windows"].values():
                _require(all(type(n) is int for n in record.values())
                         and 0 <= record["repeatOldCustomers"] <= record["activeOldCustomers"] <= proof["knownOldCustomerCount"])
        _require(stored["cohortStatus"] == ("VERIFIED_SYNTHETIC_COHORT" if cohort else "INSUFFICIENT_COHORT_EVIDENCE"))
        codes = [signal["signalCode"] for signal in stored["signals"]]
        _require(codes == [code for code in PRIORITY if code in codes])
        for signal in stored["signals"]:
            code = signal["signalCode"]
            _require(code != "OLD_CUSTOMER_REPEAT_DECLINE" or cohort is not None)
            _require(signal == {"signalCode":code,"severity":SEVERITY[code],
                "evidenceRefs": _refs(row["wp10Metrics"], binding, code, cohort)})
            if code != "INSUFFICIENT_EVIDENCE":
                _require(len(signal["evidenceRefs"]) >= 2 * len(REQUIRED[code]))


def eligibility(record):
    """Apply only the published guard fields. Do not derive or classify statistics."""
    codes = [row["signalCode"] for row in record["signals"]]
    if "INSUFFICIENT_EVIDENCE" in codes:
        return record["dataStatus"] if record["dataStatus"] == "DATA_REPAIR" else "COLLECT_EVIDENCE"
    if "STABLE_OPERATIONS" in codes:
        return "NO_PROPOSAL"
    if codes or record["openRisks"]:
        return "REVIEW_REQUIRED"
    return "DEFER_TO_FROZEN"


def bind_guard(record, publication_hash, receipt, status, candidate):
    binding = record["binding"]
    _require(all(receipt[key] == binding[field] for key,field in
                 (("task_id","taskId"),("run_id","runId"),("generation_id","generationId"),("fence","fence"))))
    _require(type(receipt["report_hash"]) is str and HEX.fullmatch(receipt["report_hash"])
             and receipt.get("dataset_hash") == binding["datasetHash"])
    _require(str(UUID(receipt["checkpoint_id"])) == receipt["checkpoint_id"])
    return {"contractVersion": GUARD_CONTRACT, "signalVersion": CONTRACT,
            "shopId": binding["shopId"], "sourceTaskId": binding["taskId"], "sourceRunId":binding["runId"],
            "generationId":binding["generationId"],"fence":binding["fence"],"datasetHash":binding["datasetHash"],
            "reportHash":receipt["report_hash"], "checkpointId":receipt["checkpoint_id"],
            "signalPublicationHash":publication_hash,"signalSetHash":record["signalSetHash"],
            "decision":status,"eligible":candidate}
