"""Read-only partner to the frozen marketing and portfolio rules."""
import json
from pathlib import Path
import sys

from business_signals import KEY, eligibility
from discount_cost_assessment import evaluate
from discount_cost_control_strategy import CANDIDATE, RULE, STRATEGY, THRESHOLDS, preview
from marketing_projection import hashed, pinned_source
from strategy_fit_preview import read_published_projection

VERSION="discount-guardrail-shadow.v1"
NEW="NEW_VOUCHER_ISSUANCE"
EXISTING="EXISTING_VOUCHER_REDEMPTION"
NON_DISCOUNT="NON_DISCOUNT_ACTION"
UNKNOWN="UNKNOWN_EXPOSURE"
EXPOSURES={
    "STOCK_LIMITED_VOUCHER_PLAN":NEW,"EXPAND_VOUCHER_AUDIENCE":NEW,"LOWER_VOUCHER_THRESHOLD":NEW,
    "EXISTING_VOUCHER_REDEMPTION":EXISTING,
    **{code:NON_DISCOUNT for code in ("BUSINESS_ANALYSIS","COLLECT_EVIDENCE","REFUND_RECONCILIATION",
       "PRODUCT_STRUCTURE_REVIEW","NON_DISCOUNT_MARKETING","CONTENT_OPERATIONS","STORE_IMPROVEMENT")},
}
BLOCKS={
    "DESIGN_ELIGIBLE":"WOULD_BLOCK_DISCOUNT_ISSUANCE",
    "REFUND_RECONCILIATION_FIRST":"WOULD_REQUIRE_REFUND_RECONCILIATION",
    "NEEDS_EVIDENCE":"WOULD_REQUIRE_EVIDENCE",
    "REVIEW_REQUIRED":"WOULD_BLOCK_BY_REVIEW_STATE",
}
PASS="WOULD_PASS_TO_EXISTING_GATES"


def disposition(status,code):
    exposure=EXPOSURES.get(code,UNKNOWN)
    if exposure==UNKNOWN:
        return exposure,"UNCLASSIFIED_REQUIRES_REVIEW"
    if exposure==NON_DISCOUNT:
        return exposure,"OUT_OF_SCOPE_NON_DISCOUNT"
    if exposure==EXISTING or status=="NO_ACTION":
        return exposure,PASS
    return exposure,BLOCKS.get(status,"WOULD_REQUIRE_EVIDENCE")


def existing_gate(row, signal, code, recommend):
    """Consume the same WP9 publication proof and WP10 advice as the original plan."""
    if EXPOSURES.get(code) in (NON_DISCOUNT,EXISTING):
        return {"status":"DEFER_TO_EXISTING_ACTION_FLOW","budgetEligible":False}
    if code!="STOCK_LIMITED_VOUCHER_PLAN" or not row or not row["diagnosis"]:
        return {"status":"LEGACY_UNSUPPORTED","budgetEligible":False}
    strategy=recommend(row["diagnosis"])
    snapshot=row["wp9Snapshot"]
    quality=row["qualityEvaluation"]
    accepted=bool(row["status"]=="ELIGIBLE" and eligibility(signal)=="DEFER_TO_FROZEN"
                  and strategy["budgetEligible"] and strategy["selectedStrategyType"]==code and snapshot
                  and snapshot["ruleValidationResult"]["accepted"] and quality and quality["result_status"]!="BLOCKED")
    if accepted:
        rule=snapshot["ruleValidationResult"]
        strategy.update(nativeProposalMaxCostCents=rule["cost"],nativeDiscountUnitCents=rule["unitDiscount"])
    return {"status":"LEGACY_ELIGIBLE" if accepted else "LEGACY_REJECTED","budgetEligible":accepted,
            "advice":strategy,"wp9SnapshotHash":hashed(snapshot),"wp9EvaluationHash":hashed(quality)}


def decision(design, row, signal, code, recommend):
    binding=design["binding"]
    if row and row["shopId"]!=binding["shopId"] or signal and signal["binding"]["shopId"]!=binding["shopId"]:
        raise ValueError("SHADOW_SOURCE_SCOPE_MISMATCH")
    klass,outcome=disposition(design["eligibility"]["status"],code)
    legacy=existing_gate(row,signal,code,recommend)
    eligible=klass==NEW and outcome==PASS and legacy["budgetEligible"]
    source={k:binding[k] for k in ("taskId","shopId","reportHash","checkpointId","signalHash","ledgerHash","reviewId","reviewVersion")}
    body={"contractVersion":VERSION,"mode":"SHADOW_ONLY",**source,"qualificationHash":design["sourceQualificationHash"],
        "designDecisionHash":design["decisionHash"],"candidateCode":CANDIDATE,"candidateVersion":design["strategyVersion"],
        "ruleVersion":design["ruleVersion"],"thresholdVersion":design["thresholdVersion"],"strategyCode":code,
        "exposureClass":klass,"guardrailDecision":outcome,
        "blockedReason":outcome if outcome not in (PASS,"OUT_OF_SCOPE_NON_DISCOUNT") else None,
        "downstreamEligibility":legacy["status"],"budgetSimulationStatus":"ELIGIBLE_FOR_ISOLATED_SIMULATION" if eligible else "NOT_RESERVED",
        "executionAllowed":False,"registrationStatus":"NOT_REGISTERED"}
    result={**body,"shadowDecisionId":"shadow_"+hashed(body)}
    return {**result,"decisionHash":hashed(result)},legacy


def published_batch(report,receipt,shop,reviews,recommend,codes=tuple(EXPOSURES)):
    projection=read_published_projection(report,receipt)
    if not projection:
        return {"contractVersion":VERSION,"status":"LEGACY_SIGNAL_EXTENSION_UNAVAILABLE","decisions":[]}
    design=preview(evaluate(report,receipt,shop,reviews))
    row=next(r for r in projection["stores"] if r["shopId"]==shop)
    signal=next(r for r in projection[KEY]["stores"] if r["binding"]["shopId"]==shop)
    return {"contractVersion":VERSION,"status":"SHADOW_ONLY","decisions":[decision(design,row,signal,code,recommend)[0] for code in codes]}


if __name__=="__main__":
    report,receipt,shop,reviews=json.load(sys.stdin)
    config=json.loads(Path(sys.argv[1]).read_bytes())
    sys.path.insert(0,str(pinned_source(config)))
    from strategy import recommend
    print(json.dumps(published_batch(report,receipt,shop,reviews,recommend),ensure_ascii=False,separators=(",",":")))
