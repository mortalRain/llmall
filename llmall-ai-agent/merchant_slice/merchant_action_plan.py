"""Deterministic manual plans bound to a published report and an OWNER review."""
from pathlib import Path
import json
import sys

from business_signals import KEY, MINIMUM_PAID, PERIODS, _fact
from marketing_projection import hashed
from strategy_fit_preview import REVIEW_STATES, check_anchors, read_published_projection

CONTRACT = "merchant-action-plan.v1"
RULES = "merchant-action-rules.v1"
CATALOG = json.loads(Path(__file__).with_name("merchant_action_catalog.v1.json").read_bytes())
ACTIONS = {action["code"]: action for action in CATALOG["actions"]}
OWNER_ACTIONS = {
    "PAYMENT_CONVERSION_DECLINE": "PAYMENT_FUNNEL_INVESTIGATION",
    "OLD_CUSTOMER_REPEAT_DECLINE": "COHORT_EVIDENCE_COLLECTION",
    "EXCESSIVE_DISCOUNT_COST": "DISCOUNT_EXPOSURE_AUDIT",
    "TRAFFIC_UP_NET_RECEIPTS_DOWN": "REVENUE_RECONCILIATION",
}
PUBLIC_TYPES = {"DATA_COLLECTION": "DATA_COLLECTION_PLAN", "REVENUE_RECONCILIATION": "REVENUE_RECONCILIATION_PLAN"}


def observations(store, binding, names):
    bundle = store["wp10Metrics"]
    if bundle is None:
        return []
    return [{"metric": name, **{period: _fact(bundle, binding, period, name) for period in PERIODS}} for name in names]


def available(facts, names):
    return (len(facts) == len(names) and all(
        row[p]["status"] == "AVAILABLE" and row[p]["value"] is not None for row in facts for p in PERIODS))


def select(code, decision, signal_set):
    if code == "STABLE_OPERATIONS":
        return "NO_ACTION"
    if code == "INSUFFICIENT_EVIDENCE" or signal_set["dataStatus"] != "COMPLETE":
        return "DATA_COLLECTION"
    if decision == "DISPUTED":
        return "DISPUTE_RECONCILIATION"
    if decision == "DEFERRED":
        return "DEFERRED_ACTION"
    if decision == "EVIDENCE_PENDING":
        return "COHORT_EVIDENCE_COLLECTION" if code == "OLD_CUSTOMER_REPEAT_DECLINE" else "DATA_COLLECTION"
    if decision == "OWNER_CONFIRMED":
        return OWNER_ACTIONS[code]
    return None


def build(report, receipt, shop, reviews, *, history_signal=None):
    projection = read_published_projection(report, receipt)
    view = "HISTORICAL_REVIEW" if history_signal else "CURRENT_REVIEW"
    result = {"contractVersion": CONTRACT, "taskId": report["task_id"], "shopId": shop, "view": view, "outcomes": []}
    if projection is None:
        return {**result, "status": "LEGACY_SIGNAL_EXTENSION_UNAVAILABLE"}
    store = next((row for row in projection["stores"] if row["shopId"] == shop), None)
    signals = next((row for row in projection[KEY]["stores"] if row["binding"]["shopId"] == shop), None)
    if store is None or signals is None:
        raise ValueError("ACTION_PLAN_SHOP_NOT_FOUND")
    latest = check_anchors(reviews, signals, report["task_id"], receipt, shop)
    if history_signal and (len(reviews) != 1 or set(latest) != {history_signal}):
        raise ValueError("ACTION_PLAN_HISTORY_REVIEW_MISMATCH")
    for signal in signals["signals"]:
        code = signal["signalCode"]
        if history_signal and code != history_signal:
            continue
        review = latest.get(code)
        decision = REVIEW_STATES[review["reviewAction"]] if review else "REVIEW_PENDING"
        selected = select(code, decision, signals)
        base = {"signalCode": code, "decisionState": decision, "reviewId": review["reviewId"] if review else None,
                "reviewVersion": review["reviewVersion"] if review else None,
                "reportHash": receipt["report_hash"], "checkpointId": receipt["checkpoint_id"],
                "signalHash": signals["signalSetHash"]}
        if selected is None or selected == "NO_ACTION":
            result["outcomes"].append({**base, "status": "NO_ACTION" if selected else "REVIEW_PENDING",
                "actionType": selected, "plan": None, "explanation": ACTIONS["NO_ACTION"]["businessProblem"]
                if selected else "等待 OWNER 完成复核，再确定适用的人工行动。"})
            continue
        action = ACTIONS[selected]
        names = action["metricIds"]
        if selected == "DEFERRED_ACTION" and code == "EXCESSIVE_DISCOUNT_COST":
            names = ACTIONS["DISCOUNT_EXPOSURE_AUDIT"]["metricIds"]
        if selected == "DISPUTE_RECONCILIATION" and code == "PAYMENT_CONVERSION_DECLINE":
            names = ACTIONS["PAYMENT_FUNNEL_INVESTIGATION"]["metricIds"]
        facts = observations(store, signals["binding"], names)
        if selected in OWNER_ACTIONS.values() and decision == "OWNER_CONFIRMED" and not available(facts, names):
            selected = "DATA_COLLECTION"
            action = ACTIONS[selected]
            facts = observations(store, signals["binding"], action["metricIds"])
        if code not in action["signalCodes"] or decision not in action["allowedDecisionStates"]:
            raise ValueError("ACTION_CATALOG_SCOPE_MISMATCH")
        binding = {**base, "taskId": report["task_id"], "shopId": shop}
        refs = list(dict.fromkeys([*signal["evidenceRefs"],
            *(row[p]["evidenceRef"] for row in facts for p in PERIODS if row[p]["status"] == "AVAILABLE")]))
        plan = {**binding, "planId": "plan_" + hashed([CONTRACT, RULES, CATALOG["contractVersion"], binding]),
                "actionType": PUBLIC_TYPES.get(selected, selected), "catalogActionCode": selected,
                "actionTitle": action["title"], "businessProblem": action["businessProblem"], "evidenceRefs": refs,
                "actionSteps": action["actionSteps"], "requiredEvidence": action["requiredEvidence"],
                "expectedObservation": action["expectedObservation"], "riskReasons":action["riskReasons"],
                "stopConditions": action["stopConditions"], "observations": facts,
                "budgetImpact": "ZERO_SPEND", "executionMode": "MANUAL_REVIEW_ONLY",
                "catalogVersion": CATALOG["contractVersion"], "ruleVersion": RULES}
        sample = next((fact for fact in facts if fact["metric"] == "paidOrderCount"), None)
        if selected == "DATA_COLLECTION":
            plan["sampleGate"] = {"minimumPerWindow": MINIMUM_PAID, "dataStatus": signals["dataStatus"],
                                  **{p + "Paid": sample[p]["value"] if sample else None for p in PERIODS}}
        if selected == "COHORT_EVIDENCE_COLLECTION" and signals["cohort"]:
            proof = signals["cohort"]["proof"]
            plan["cohort"] = {"knownOldCustomerCount": proof["knownOldCustomerCount"], "windows": proof["windows"]}
        status = "COLLECT_EVIDENCE" if selected == "DATA_COLLECTION" else decision
        result["outcomes"].append({**base, "status": status, "actionType": plan["actionType"],
                                   "plan": {**plan, "planHash": hashed(plan)}})
    return {**result, "status": "SIMULATION_ONLY"}


if __name__ == "__main__":
    report, receipt, shop, reviews, history_signal = json.load(sys.stdin)
    print(json.dumps(build(report, receipt, shop, reviews, history_signal=history_signal),
                     ensure_ascii=False, separators=(",", ":")))
