"""Read-only research assessment from a verified, already published ledger."""
import json
import sys

from business_signals import KEY as SIGNALS, MINIMUM_PAID
from marketing_projection import hashed
from strategy_fit_preview import REVIEW_STATES, check_anchors, read_published_projection
from voucher_cost_ledger import KEY

ASSESSMENT = "discount-cost-assessment.v1"
QUALIFICATION = "strategy-candidate-qualification.v1"
CANDIDATE = "DISCOUNT_COST_CONTROL_RESEARCH"
EFFECT = "NOT_ESTABLISHED"
SIGNAL = "EXCESSIVE_DISCOUNT_COST"
PRESSURE = {"minimumCurrentDiscountBpsExclusive":400,"minimumIncreaseBps":300,"refundShareIncreaseBps":500}


def classify(ledger):
    base={"contractVersion":ASSESSMENT,"thresholds":PRESSURE,"minimumPaidPerWindow":MINIMUM_PAID,
          "ledgerHash":ledger["ledgerHash"],"issues":ledger["issues"],"effectEvidenceStatus":EFFECT}
    if ledger["reconciliationStatus"]!="RECONCILED":
        return {**base,"status":"NEEDS_RECONCILIATION","metrics":None}
    metrics={p:w["metrics"] for p,w in ledger["windows"].items()}
    before,now=(metrics[p] for p in ("previous","current"))
    if min(before["paidOrderCount"],now["paidOrderCount"])<MINIMUM_PAID:
        return {**base,"status":"COLLECT_EVIDENCE","metrics":metrics}
    discount_delta=now["discountCostShareBps"]-before["discountCostShareBps"]
    refund_delta=now["refundShareBps"]-before["refundShareBps"]
    cost=now["discountCostShareBps"]>PRESSURE["minimumCurrentDiscountBpsExclusive"] and discount_delta>=PRESSURE["minimumIncreaseBps"]
    refund=refund_delta>=PRESSURE["refundShareIncreaseBps"]
    status=("REFUND_RECONCILIATION_REQUIRED" if refund else "COST_PRESSURE_REVIEW" if cost else
            "NO_ACTION" if now["actualDiscountCents"]==before["actualDiscountCents"]==0 else "NORMAL_COST_RANGE")
    return {**base,"status":status,"metrics":metrics,"discountPressure":cost,"refundPressure":refund,
            "discountShareDeltaBps":discount_delta,"refundShareDeltaBps":refund_delta,
            "uncertainties":["优惠金额及订单量可同期变化。","退款、优惠与净收款分列；同向或反向变化不足以证明因果。"]}


def qualify(assessment,decision):
    status=assessment["status"]
    if status in {"NEEDS_RECONCILIATION","REFUND_RECONCILIATION_REQUIRED"}:
        value="NEEDS_RECONCILIATION"
    elif status=="COLLECT_EVIDENCE" or status=="NEEDS_EVIDENCE":
        value="NEEDS_EVIDENCE"
    elif status=="BLOCKED_BY_REVIEW_STATE" or (status=="COST_PRESSURE_REVIEW" and decision!="OWNER_CONFIRMED"):
        value="BLOCKED_BY_REVIEW_STATE"
    elif status=="COST_PRESSURE_REVIEW":
        value="READY_FOR_WP9_DESIGN"
    else:
        value="NOT_APPLICABLE"
    result={"contractVersion":QUALIFICATION,"candidateCode":CANDIDATE,"candidateLifecycle":"DRAFT_CANDIDATE",
            "status":value,"assessmentStatus":status,"reviewState":decision,"effectEvidenceStatus":EFFECT,
            "budgetApproved":False,"registrationEnabled":False,"executionAllowed":False}
    return result


def evaluate(report,receipt,shop,reviews):
    projection=read_published_projection(report,receipt)
    base={"contractVersion":ASSESSMENT,"taskId":report["task_id"],"shopId":shop,
          "reportHash":receipt["report_hash"],"checkpointId":receipt["checkpoint_id"]}
    if projection is None:
        return {**base,"status":"LEGACY_SIGNAL_EXTENSION_UNAVAILABLE"}
    signal=next((s for s in projection[SIGNALS]["stores"] if s["binding"]["shopId"]==shop),None)
    if not signal:
        raise ValueError("DISCOUNT_STORE_BINDING")
    review=check_anchors(reviews,signal,report["task_id"],receipt,shop).get(SIGNAL)
    decision=REVIEW_STATES[review["reviewAction"]] if review else "REVIEW_PENDING"
    ledger=next((l for l in projection.get(KEY,()) if l["shopId"]==shop),None)
    if ledger:
        assessment=classify(ledger)
    else:
        status="BLOCKED_BY_REVIEW_STATE" if decision in {"DEFERRED","DISPUTED","EVIDENCE_PENDING"} else "NEEDS_EVIDENCE"
        assessment={"contractVersion":ASSESSMENT,"status":status,"ledgerHash":None,"metrics":None,
                    "issues":["VOUCHER_LEDGER_EVIDENCE_UNAVAILABLE"],"effectEvidenceStatus":EFFECT}
    result=qualify(assessment,decision)
    binding={**base,"runId":report["run_id"],"generationId":report["generation_id"],"fence":report["fence"],
        "datasetHash":receipt["dataset_hash"],"signalHash":signal["signalSetHash"],"reviewId":review["reviewId"] if review else None,
        "reviewVersion":review["reviewVersion"] if review else None,"ledgerHash":assessment["ledgerHash"]}
    qualification={**result,"binding":binding}
    # Compact review view. The full immutable evidence remains in the published report.
    proof={key:ledger[key] for key in ("previousWindow","currentWindow","reconciliationStatus","evidenceRefs",
          "voucherLedgerHash","paidLedgerHash","refundLedgerHash","ledgerHash")} if ledger else None
    return {**binding,"status":result["status"],"assessment":assessment,"ledger":proof,
            "qualification":{**qualification,"qualificationHash":hashed(qualification)}}


if __name__=="__main__":
    report,receipt,shop,reviews=json.load(sys.stdin)
    print(json.dumps(evaluate(report,receipt,shop,reviews),ensure_ascii=False,separators=(",",":")))
