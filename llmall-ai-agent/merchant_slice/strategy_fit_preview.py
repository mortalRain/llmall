"""Read-only strategy eligibility and the immutable WP4 review resolution."""
from pathlib import Path
import json
import re
import sys
from uuid import UUID

from business_signals import CONTRACT as SIGNAL_CONTRACT, KEY
from marketing_contract import EXTENSION, decode
from marketing_projection import hashed, pinned_source

RESOLUTION = "merchant-decision-resolution.v1"
PREVIEW = "strategy-fit-preview.v1"
CATALOG = "wp9-wp10-strategy-catalog.v1"
REVIEW_STATES = {
    "CONFIRM_ISSUE": "OWNER_CONFIRMED",
    "DISPUTE_FINDING": "DISPUTED",
    "REQUEST_EVIDENCE": "EVIDENCE_PENDING",
    "DEFER_REVIEW": "DEFERRED",
}
PROTECTED = {"STABLE_OPERATIONS": "NO_ACTION", "INSUFFICIENT_EVIDENCE": "COLLECT_EVIDENCE"}

EXPLANATIONS = {
    "NO_ACTION": "现有证据无需额外营销行动。",
    "COLLECT_EVIDENCE": "需要先补足有效支付样本和数据覆盖。",
    "DISPUTED": "最新复核提出异议，请先核对原信号。",
    "EVIDENCE_PENDING": "最新复核要求补充证据。",
    "DEFERRED": "商家已暂缓此问题。",
    "MANUAL_REVIEW_ONLY": "此问题需先由 OWNER 完成复核。",
    "NO_COMPATIBLE_STRATEGY": "现有策略目录不支持此问题，建议沿已发布证据人工复核。",
}


def resolve(records):
    """Choose the highest stored version per signal. Never compare client clocks."""
    latest = {}
    seen = {}
    for row in records:
        key = (row["taskId"], row["shopId"], row["signalCode"])
        version = row["reviewVersion"]
        if type(version) is not int or version < 1 or row["reviewAction"] not in REVIEW_STATES:
            raise ValueError("REVIEW_VERSION_INVALID")
        identity = (*key, version)
        if identity in seen and seen[identity] != row:
            raise ValueError("REVIEW_VERSION_CONFLICT")
        seen[identity] = row
        if key not in latest or latest[key]["reviewVersion"] < version:
            latest[key] = row
    return list(latest.values())


def check_anchors(records, signal_set, task, receipt, shop):
    signals = {row["signalCode"]: row for row in signal_set["signals"]}
    for row in records:
        matches = {
            "taskId": task, "shopId": shop, "reportHash": receipt["report_hash"],
            "checkpointId": receipt["checkpoint_id"], "signalHash": signal_set["signalSetHash"],
            "signalContractVersion": SIGNAL_CONTRACT,
        }
        signal = signals.get(row["signalCode"])
        if (any(row.get(k) != value for k, value in matches.items()) or not signal
                or row.get("evidenceRefs") != signal["evidenceRefs"]
                or not re.fullmatch("[1-9][0-9]*", row.get("reviewerId") or "")):
            raise ValueError("REVIEW_SOURCE_MISMATCH")
        if str(UUID(row["reviewId"])) != row["reviewId"]:
            raise ValueError("REVIEW_ID_INVALID")
    return {row["signalCode"]: row for row in resolve(records)}


def confirmed_conditions(store, signal_set, signal, frozen):
    """Assess the gates without creating a WP9 draft or invoking a budget ledger."""
    d = store["diagnosis"]
    coverage = (signal_set["dataStatus"] == "COMPLETE" and d is not None
                and d["evidenceStatus"] != "BLOCKED" and d["sampleAdequate"] is True)
    snapshot = store["wp9Snapshot"]
    quality = store["qualityEvaluation"]
    checked = (snapshot is not None and quality is not None and
               snapshot["ruleValidationResult"].get("accepted") is True and
               quality["result_status"] != "BLOCKED")
    advisory = None
    if coverage and signal["evidenceRefs"]:
        sys.path.insert(0, str(frozen))
        from strategy import recommend
        advisory = recommend(d)
    # WP10 v1 has one configurable strategy. Its published support is for
    # capped growth/demand validation, neither of which is a BusinessSignalSetV1
    # signal. The other selected advice types are guidance, not configurations.
    unmet = ["SIGNAL_NOT_SUPPORTED_BY_CATALOG"]
    matched = []
    if coverage:
        matched.append("DUAL_WINDOW_COVERAGE_AND_SAMPLE")
    else:
        unmet.append("STRATEGY_COVERAGE_OR_SAMPLE_INADEQUATE")
    if signal["evidenceRefs"]:
        matched.append("PUBLISHED_SIGNAL_EVIDENCE")
    else:
        unmet.append("STRATEGY_EVIDENCE_MISSING")
    if checked:
        matched.append("PUBLISHED_WP9_QUALITY_GATE")
    else:
        unmet.append("WP9_QUALITY_GATE_UNAVAILABLE")
    # A business signal cannot skip into a different voucher's budget envelope.
    unmet.append("WP10_BUDGET_QUALIFICATION_UNAVAILABLE")
    return matched, unmet, advisory


def read_published_projection(report, receipt):
    if (hashed(report) != receipt["report_hash"] or
            any(report[k] != receipt[k] for k in ("task_id", "run_id", "generation_id", "fence"))):
        raise ValueError("PREVIEW_PUBLICATION_MISMATCH")
    if str(UUID(receipt["checkpoint_id"])) != receipt["checkpoint_id"]:
        raise ValueError("PREVIEW_CHECKPOINT_INVALID")
    extension = report.get(EXTENSION)
    if extension is None:
        return None
    projection = decode({k: v for k, v in report.items() if k != EXTENSION}, extension, receipt["dataset_hash"])
    return projection if KEY in projection else None


def build(report, receipt, shop, reviews, frozen):
    projection = read_published_projection(report, receipt)
    if projection is None:
        return {"contractVersion": PREVIEW, "status": "LEGACY_SIGNAL_EXTENSION_UNAVAILABLE", "previews": []}
    store = next((row for row in projection["stores"] if row["shopId"] == shop), None)
    signal_set = next((item for item in projection[KEY]["stores"] if item["binding"]["shopId"] == shop), None)
    if store is None or signal_set is None:
        raise ValueError("PREVIEW_SHOP_NOT_FOUND")
    latest = check_anchors(reviews, signal_set, report["task_id"], receipt, shop)
    previews = []
    for signal in signal_set["signals"]:
        code = signal["signalCode"]
        review = latest.get(code)
        decision = REVIEW_STATES[review["reviewAction"]] if review else "REVIEW_PENDING"
        status = PROTECTED.get(code)
        matched = ["VERIFIED_REPORT_AND_CHECKPOINT", "BOUND_SIGNAL"]
        unmet = []
        advisory = None
        if status:
            unmet.append("STABLE_SIGNAL_REQUIRES_NO_ACTION" if status == "NO_ACTION" else "INSUFFICIENT_EVIDENCE")
        elif decision == "OWNER_CONFIRMED":
            matched.append("LATEST_OWNER_CONFIRMATION")
            extra, unmet, advisory = confirmed_conditions(store, signal_set, signal, frozen)
            matched.extend(extra)
            status = "NO_COMPATIBLE_STRATEGY"
        else:
            status = "MANUAL_REVIEW_ONLY" if decision == "REVIEW_PENDING" else decision
            unmet.append("LATEST_OWNER_CONFIRMATION_REQUIRED")
        binding = {"reportHash": receipt["report_hash"], "checkpointId": receipt["checkpoint_id"],
                   "signalHash": signal_set["signalSetHash"], "signalCode": code,
                   "reviewId": review["reviewId"] if review else None,
                   "reviewVersion": review["reviewVersion"] if review else None}
        previews.append({**binding, "previewId": "preview_" + hashed([PREVIEW, binding]),
            "decisionState": decision, "decisionContractVersion": RESOLUTION,
            "reviewerId": review["reviewerId"] if review else None,
            "reviewAction": review["reviewAction"] if review else None,
            "strategyCode": None, "strategyCatalogVersion": CATALOG,
            "strategyRuleVersion": projection["request"]["strategyPolicyVersion"],
            "matchStatus": status, "mayEvaluateStrategyFit": False, "evidenceRefs": signal["evidenceRefs"],
            "matchedConditions": matched, "unmetConditions": unmet,
            "riskReasons": sorted(set((store["diagnosis"] or {}).get("riskCodes", [])) |
                                  {"NO_CAUSAL_OR_UPLIFT_CLAIM"}),
            "budgetEligibility": {"eligible": False, "policyVersion": projection["request"]["budgetPolicyVersion"],
                                  "reason": "NO_COMPATIBLE_WP10_BUDGET_CANDIDATE" if advisory is not None else "NOT_EVALUATED"},
            "catalogDisposition": advisory["selectedAdviceType"] if advisory else None,
            "explanation": EXPLANATIONS[status]})
    return {"contractVersion": PREVIEW, "status": "SIMULATION_ONLY", "shopId": shop,
            "taskId": report["task_id"], "previews": previews}


def main():
    config = json.loads(Path(sys.argv[1]).read_bytes())
    report, receipt, shop, reviews = json.load(sys.stdin)
    print(json.dumps(build(report, receipt, shop, reviews, pinned_source(config)),
                     ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
