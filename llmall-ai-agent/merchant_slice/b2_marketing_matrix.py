"""Build shared B2 synthetic inputs and evaluate with sealed WP9."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import gzip
import json
import os
from pathlib import Path
import sys

from forecast_parity import validation
from reproduce_marketing_parity import canonical, digest

CONTRACT = "marketing-decision-parity.v1"
FIXTURE = "NEXT53-SYNTHETIC-V1"
ROOT = Path(__file__).resolve().parents[3]
RISK = "UNCERTAIN_DEMAND"
OTHER_RISK = "REDEMPTION_TIMING"
REASON = "SMALL_CAPPED_PILOT"
OTHER_REASON = "VERIFIED_TRAFFIC_BASELINE"
MANUAL = "OWNER_MANUAL_REVIEW"
NO_EXECUTION = "NO_AUTOMATIC_EXECUTION"

# Keys are case IDs, so broad layer codes never hide a difference in another case.
REASON_EQUIVALENCES = {
    "VOUCHER_ZERO_DISCOUNT": ("INVALID_NORMAL_VOUCHER_VALUES", "INVALID_UNIT_DISCOUNT"),
    "VOUCHER_BELOW_MINIMUM_PAY": ("INVALID_NORMAL_VOUCHER_VALUES", "INVALID_UNIT_DISCOUNT"),
    "VOUCHER_DISCOUNT_ABOVE_LIMIT": ("STRATEGY_LIMIT_EXCEEDED", "INVALID_UNIT_DISCOUNT"),
    "VOUCHER_QUANTITY_ABOVE_LIMIT": ("STRATEGY_LIMIT_EXCEEDED", "INVALID_VOUCHER_QUANTITY"),
    "VOUCHER_EXCEEDS_SHOP_BUDGET": ("BUDGET_EXCEEDED_OR_MISMATCH", "MARKETING_STORE_BUDGET_EXCEEDED"),
    "VOUCHER_ESTIMATE_NOT_RECOMPUTABLE": ("COST_NOT_RECOMPUTABLE", "MARKETING_COST_MISMATCH"),
    "STRATEGY_WRONG_TYPE": ("literal_error", "UNSUPPORTED_MARKETING_STRATEGY"),
    "STRATEGY_WRONG_CURRENCY": ("literal_error", "INVALID_MARKETING_CURRENCY"),
    "STRATEGY_WRONG_AUDIENCE": ("literal_error", "MARKETING_BUSINESS_CONDITIONS_MISMATCH"),
    "EVIDENCE_BOUND_TO_WRONG_SHOP": ("SHOP_CONTEXT_MISMATCH", "MARKETING_EVIDENCE_BINDING_MISMATCH"),
    "EVIDENCE_INVALID_REFERENCE": ("EVIDENCE_MISMATCH", "MARKETING_EVIDENCE_BINDING_MISMATCH"),
    "EVIDENCE_ANALYSIS_INSUFFICIENT": ("INSUFFICIENT_EVIDENCE", "MARKETING_EVIDENCE_BINDING_MISMATCH"),
    "EVIDENCE_INVALID_DRAFT_DIGEST": ("STATE_DIGEST_MISMATCH", "MARKETING_EVIDENCE_BINDING_MISMATCH"),
}


def forecast_category(case_id):
    if case_id in {"INCREASING", "EQUAL", "ZERO_AND_MAX", "BOTH_NULL", "ONE_NULL", "MISSING_LOW",
                   "NEGATIVE", "HIGH_ABOVE_MAX", "INVERTED_EFFECT_RANGE"}:
        return "FORECAST_RANGE"
    if case_id in {"BAD_KIND", "BAD_METRIC", "BAD_VALIDATION_STATUS", "SHAPE_ERROR_PRECEDES_RELATION", "FIRST_SCHEMA_ERROR"}:
        return "FORECAST_STATUS_AND_PRECEDENCE"
    return "SCHEMA_AND_VALUE_TYPE"


def with_binding(case_id, category, proposal, portfolio):
    return {"caseId":case_id, "category":category, "contractVersion":CONTRACT, "fixtureVersion":FIXTURE,
            "inputHash":digest({"proposal":proposal, "portfolio":portfolio}),
            "proposalHash":digest(proposal), "proposal":proposal, "portfolio":portfolio}


def rebound(proposal):
    snapshot = proposal["snapshot"]
    draft = snapshot["marketingProposal"]
    snapshot["workflowOutput"]["draft"] = draft
    snapshot["draftDigest"] = digest(draft)
    snapshot["stateDigest"] = digest(snapshot["workflowOutput"])
    proposal["snapshotHash"] = digest(snapshot)
    proposal["qualityEvaluation"]["proposal_content_hash"] = proposal["snapshotHash"]


def changed_drafts(golden, category, changes):
    for case_id, shop_index, patch in changes:
        proposal = deepcopy(golden["proposals"][shop_index])
        proposal["snapshot"]["marketingProposal"].update(patch)
        rebound(proposal)
        yield with_binding(case_id, category, proposal, golden["budget"])


def budget_patch(quantity, pay, actual, allocation, estimated):
    return {"quantity":quantity, "payValueCents":pay, "actualValueCents":actual,
            "budgetAllocationCents":allocation, "estimatedCostRangeCents":{"low":0, "high":estimated}}


def additions(golden):
    yield from changed_drafts(golden, "DUPLICATE_POLICY", [
        ("DUPLICATE_REASON_CODE", 0, {"reasonCodes":[REASON, REASON]}),
        ("RISK_DUPLICATE_NON_ADJACENT", 2, {"riskCodes":[RISK, OTHER_RISK, RISK]}),
        ("REASON_DUPLICATE_NON_ADJACENT", 1, {"reasonCodes":[OTHER_REASON, REASON, OTHER_REASON]}),
        ("RISK_CASE_SENSITIVE", 1, {"riskCodes":[RISK, RISK.lower()]}),
        ("RISK_AND_REASON_DISTINCT_REORDERED", 2,
         {"riskCodes":[OTHER_RISK, RISK], "reasonCodes":[OTHER_REASON, REASON]}),
        ("ASSUMPTION_DUPLICATE_PRECEDENCE", 0, {"assumptions":[MANUAL, MANUAL, NO_EXECUTION]}),
        ("DUPLICATE_RISK_WITH_INVALID_REASON", 2, {"riskCodes":[RISK, RISK], "reasonCodes":[""]}),
        ("RISK_REASON_DISJOINT_ENUMS", 0, {"riskCodes":[OTHER_REASON], "reasonCodes":[OTHER_REASON]}),
    ])
    yield from changed_drafts(golden, "VOUCHER_AND_BUDGET", [
        ("VOUCHER_ZERO_DISCOUNT", 0, budget_patch(20, 200, 200, 0, 0)),
        ("VOUCHER_BELOW_MINIMUM_PAY", 1, budget_patch(20, 99, 199, 2000, 2000)),
        ("VOUCHER_DISCOUNT_ABOVE_LIMIT", 2, budget_patch(1, 100, 601, 501, 501)),
        ("VOUCHER_QUANTITY_ABOVE_LIMIT", 0, budget_patch(101, 100, 101, 101, 101)),
        ("VOUCHER_EXCEEDS_SHOP_BUDGET", 1, budget_patch(21, 100, 200, 2100, 2100)),
        ("VOUCHER_ESTIMATE_NOT_RECOMPUTABLE", 2, budget_patch(20, 100, 200, 2000, 1900)),
    ])
    yield from changed_drafts(golden, "STRATEGY_AND_RISK", [
        ("STRATEGY_WRONG_TYPE", 0, {"strategyType":"MARKETING_REWARD"}),
        ("STRATEGY_WRONG_CURRENCY", 1, {"currency":"USD_CENT"}),
        ("STRATEGY_WRONG_AUDIENCE", 2, {"targetAudience":"ALL_CUSTOMERS"}),
        ("STRATEGY_SUPPORTED_AT_BUDGET_BOUNDARY", 2, {}),
    ])
    yield from changed_drafts(golden, "EVIDENCE_AND_IDENTITY", [
        ("EVIDENCE_INVALID_REFERENCE", 1, {"evidenceRefs":["e"*64]}),
    ])
    for case_id, index, field, value in [
        ("EVIDENCE_BOUND_TO_WRONG_SHOP", 0, "shopId", "303"),
        ("EVIDENCE_ANALYSIS_INSUFFICIENT", 1, "analysisStatus", "INSUFFICIENT_EVIDENCE"),
        ("EVIDENCE_INVALID_DRAFT_DIGEST", 2, None, "f"*64),
    ]:
        proposal = deepcopy(golden["proposals"][index])
        if field:
            evidence = proposal["snapshot"]["evidencePackage"]
            evidence[field] = value
            evidence["evidenceDigest"] = digest({k:v for k,v in evidence.items() if k!="evidenceDigest"})
            proposal["snapshot"]["evidenceDigest"] = evidence["evidenceDigest"]
            proposal["qualityEvaluation"]["evidence_digest"] = evidence["evidenceDigest"]
            rebound(proposal)
        else:
            proposal["snapshot"]["draftDigest"] = value
            proposal["snapshotHash"] = digest(proposal["snapshot"])
        yield with_binding(case_id, "EVIDENCE_AND_IDENTITY", proposal, golden["budget"])


def read(path):
    return json.loads(path.read_bytes())


def verify_rows(rows):
    assert len(rows) >= 30
    ids = {x["caseId"] for x in rows}
    assert len(ids)==len(rows)==len({x["inputHash"] for x in rows})
    assert set(REASON_EQUIVALENCES) <= ids
    for row in rows:
        assert digest({"proposal":row["proposal"], "portfolio":row["portfolio"]})==row["inputHash"]
        assert digest(row["proposal"])==row["proposalHash"]
    return rows


def build(args):
    rows = [{**r, "category":forecast_category(r["caseId"])} for r in read(args.forecast)]
    assert len(rows)==23
    witness = read(args.witness)
    risk = with_binding(witness["case"], "DUPLICATE_POLICY", witness["proposal"], witness["portfolio"])
    assert risk["inputHash"]==witness["inputHash"]=="ae7924694b8198a16c002f6e30decfed3f3fe6905cabef96f27f689bd62192a5"
    assert risk["proposalHash"]==witness["proposalHash"]=="ae0ac590959deb3ecc80f6db3b8b011843ff61e19a82aaea3bb5d4e0c6debe6c"
    golden = json.loads(gzip.decompress(args.fixture.read_bytes()))
    args.inputs.write_bytes(canonical(verify_rows([*rows, risk, *additions(golden)]))+b"\n")


def run_python(args):
    sys.path.insert(0, str(args.frozen.resolve()))
    import bootstrap
    from contracts import ProposalSnapshot
    from pydantic import ValidationError
    rows = verify_rows(read(args.inputs))
    result = []
    for row in reversed(rows) if args.reverse else rows:
        actual = validation(row, ProposalSnapshot, ValidationError)
        if row["caseId"] in REASON_EQUIVALENCES:
            python, java = REASON_EQUIVALENCES[row["caseId"]]
            assert actual["pythonDecision"]=="REJECT" and actual["pythonReason"]==python, actual
            code = java
        else:
            code = actual["pythonReason"] if actual["pythonDecision"]=="REJECT" else "JAVA_DECISION_PASS"
        actual.update(category=row["category"], expectedJavaReason=code,
                      testTimestamp=datetime.now(timezone.utc).isoformat())
        result.append(actual)
    summary = {"processId":os.getpid(), "reverse":args.reverse, "cases":result}
    args.results.write_bytes(canonical(summary)+b"\n")
    print(f"WP9 Python process {os.getpid()}: {len(result)} cases {'reverse' if args.reverse else 'forward'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build_cmd = sub.add_parser("build")
    build_cmd.add_argument("--forecast", type=Path, default=ROOT/"B1/FORECAST-INPUTS.json")
    build_cmd.add_argument("--witness", type=Path, default=ROOT/"B1/DUPLICATE-RISK-CODE-WITNESS.json")
    build_cmd.add_argument("--fixture", type=Path, required=True)
    build_cmd.add_argument("--inputs", type=Path, required=True)
    validate_cmd = sub.add_parser("validate")
    validate_cmd.add_argument("--frozen", type=Path, required=True)
    validate_cmd.add_argument("--inputs", type=Path, required=True)
    validate_cmd.add_argument("--results", type=Path, required=True)
    validate_cmd.add_argument("--reverse", action="store_true")
    args = parser.parse_args()
    (build if args.command=="build" else run_python)(args)


if __name__=="__main__":
    main()
