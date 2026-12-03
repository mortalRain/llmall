"""Versioned decision on an already verified WP7 research assessment."""
import json
import sys

from business_signals import MINIMUM_PAID
from discount_cost_assessment import ASSESSMENT, CANDIDATE, PRESSURE, QUALIFICATION, evaluate, qualify
from marketing_projection import hashed

STRATEGY="discount-cost-control-strategy.v1"
RULE="discount-strategy-eligibility.v1"
THRESHOLDS="discount-guardrail-research-parameters.v1"
PREVIEW="discount-strategy-preview.v1"
UNESTABLISHED="NOT_ESTABLISHED"
METRICS=["paidOrderCount","actualDiscountCents","paidAmountCents","refundAmountCents",
         "netReceiptsCents","discountCostShareBps","avgDiscountPerPaidOrderCentsFloor"]
ACTIONS={
 "PAUSE_NEW_ISSUANCE":{"condition":"Confirmed abnormal costs and reconciled refunds",
  "manualDesign":"Time-box future issuance only; protect already issued offers; review conversion and net receipts before resuming."},
 "NARROW_ELIGIBILITY":{"condition":"Verified eligible segments, coverage and protected remaining audience",
  "manualDesign":"Review an existing bounded audience, retain the control, and avoid excluding all customers."},
 "REDUCE_DISCOUNT_CAP":{"condition":"Verified checkout and refund evidence plus protocol-backed counterfactual",
  "manualDesign":"Compare bounded alternatives against current policy; do not recommend an optimal amount."},
 "HOLD_CURRENT_POLICY":{"condition":"Normal costs, unresolved eligibility, or material conversion uncertainty",
  "manualDesign":"Preserve current terms and monitor conversion, costs, refunds and net receipts."},
 "REFUND_RECONCILIATION_FIRST":{"condition":"Elevated or unverified refunds",
  "manualDesign":"Match refund events to original payments before comparing discount actions."},
 "COLLECT_EVIDENCE":{"condition":"Missing verified source or fewer than 30 settled orders in either window",
  "manualDesign":"Complete both windows and reconcile order, payment and voucher records."},
 "NO_ACTION":{"condition":"No material discount exposure or actionable pressure",
  "manualDesign":"Continue ordinary operating review."},
}

def threshold_result(metrics,current_floor,discount_growth,refund_growth):
    before,now=(metrics[name] for name in ("previous","current"))
    if min(before["paidOrderCount"],now["paidOrderCount"])<MINIMUM_PAID:
        return "COLLECT_EVIDENCE"
    if now["refundShareBps"]-before["refundShareBps"]>=refund_growth:
        return "REFUND_RECONCILIATION_REQUIRED"
    if (now["discountCostShareBps"]>current_floor and
            now["discountCostShareBps"]-before["discountCostShareBps"]>=discount_growth):
        return "COST_PRESSURE_REVIEW"
    if before["actualDiscountCents"]==now["actualDiscountCents"]==0:
        return "NO_ACTION"
    return "NORMAL_COST_RANGE"


def verified_source(source):
    qualification=source["qualification"]
    assessment=source["assessment"]
    binding=qualification["binding"]
    proof=source["ledger"]
    if (qualification["contractVersion"]!=QUALIFICATION or assessment["contractVersion"]!=ASSESSMENT
            or qualification["candidateCode"]!=CANDIDATE
            or qualification["qualificationHash"]!=hashed({k:v for k,v in qualification.items() if k!="qualificationHash"})
            or any(source.get(field)!=value for field,value in binding.items())
            or assessment["ledgerHash"]!=binding["ledgerHash"]
            or (proof and proof["ledgerHash"]!=binding["ledgerHash"])
            or (proof is None and binding["ledgerHash"] is not None)
            or any(qualification.get(k)!=v for k,v in qualify(assessment,qualification["reviewState"]).items())):
        raise ValueError("DESIGN_SOURCE_BINDING")
    if assessment["metrics"] and threshold_result(assessment["metrics"],*PRESSURE.values())!=assessment["status"]:
        raise ValueError("DESIGN_SOURCE_ASSESSMENT")
    return binding,assessment,qualification


def decision(status,review):
    if status in ("REFUND_RECONCILIATION_REQUIRED","NEEDS_RECONCILIATION"):
        return "REFUND_RECONCILIATION_FIRST","REFUND_RECONCILIATION_FIRST",["REFUND_OR_LEDGER_UNRESOLVED"]
    if status in ("COLLECT_EVIDENCE","NEEDS_EVIDENCE"):
        return "NEEDS_EVIDENCE","COLLECT_EVIDENCE",["DUAL_WINDOW_SOURCE_OR_SAMPLE_INCOMPLETE"]
    if status in ("NORMAL_COST_RANGE","NO_ACTION"):
        return "NO_ACTION",("HOLD_CURRENT_POLICY" if status=="NORMAL_COST_RANGE" else "NO_ACTION"),[]
    if status=="BLOCKED_BY_REVIEW_STATE" or (status=="COST_PRESSURE_REVIEW" and review!="OWNER_CONFIRMED"):
        return "REVIEW_REQUIRED","HOLD_CURRENT_POLICY",["LATEST_OWNER_CONFIRMATION_REQUIRED"]
    if status=="COST_PRESSURE_REVIEW":
        return "DESIGN_ELIGIBLE","PAUSE_NEW_ISSUANCE",[]
    return "NOT_APPLICABLE","NO_ACTION",[]


def preview(source):
    if source["status"]=="LEGACY_SIGNAL_EXTENSION_UNAVAILABLE":
        return {**source,"contractVersion":PREVIEW}
    binding,assessment,qualification=verified_source(source)
    status,action,unmet=decision(assessment["status"],qualification["reviewState"])
    if status=="DESIGN_ELIGIBLE" and (
            qualification["status"]!="READY_FOR_WP9_DESIGN" or not binding["reviewId"] or
            type(binding["reviewVersion"]) is not int or binding["reviewVersion"]<1 or
            source["ledger"]["reconciliationStatus"]!="RECONCILED"):
        raise ValueError("DESIGN_SOURCE_NOT_ELIGIBLE")
    options=[
        {"action":"NARROW_ELIGIBILITY","available":False,"missing":["VERIFIED_SEGMENT_SCOPE_AND_COVERAGE"]},
        {"action":"REDUCE_DISCOUNT_CAP","available":False,"missing":["VALIDATED_ACTION_LEVEL_COUNTERFACTUAL"]},
    ] if status=="DESIGN_ELIGIBLE" else []
    body={"contractVersion":PREVIEW,"candidateCode":CANDIDATE,"strategyVersion":STRATEGY,
          "ruleVersion":RULE,"thresholdVersion":THRESHOLDS,"binding":{k:v for k,v in binding.items() if k!="contractVersion"},
          "eligibility":{"contractVersion":RULE,"status":status,"reviewState":qualification["reviewState"],
                         "unmetConditions":unmet,"assessmentStatus":assessment["status"]},
          "sourceQualificationHash":qualification["qualificationHash"],"recommendedAction":action,"designOptions":options,
          "support":"VERIFIED_SYNTHETIC_OBSERVATION" if source["ledger"] and assessment["metrics"] else "INCOMPLETE",
          "observedMetrics":assessment["metrics"],"impactMetrics":METRICS,
          "refundRisk":"UNRESOLVED" if action=="REFUND_RECONCILIATION_FIRST" else
                       "REVIEWED_NO_TRIGGER" if assessment["metrics"] else "UNKNOWN",
          "costDataStatus":"NOT_VERIFIED","profitabilityEvidenceStatus":UNESTABLISHED,
          "profitOptimizationAllowed":False,"holdoutStatus":"PREREGISTRATION_DESIGN_ONLY",
          "effectEvidenceStatus":UNESTABLISHED,"candidateLifecycle":"DRAFT_CANDIDATE",
          "executionAllowed":False,"registrationEnabled":False}
    return {**body,"decisionHash":hashed(body)}


if __name__=="__main__":
    report,receipt,shop,reviews=json.load(sys.stdin)
    print(json.dumps(preview(evaluate(report,receipt,shop,reviews)),ensure_ascii=False,separators=(",",":")))
