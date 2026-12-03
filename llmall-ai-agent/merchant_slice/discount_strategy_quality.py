"""Offline quality reporting for the frozen research candidate."""
from marketing_projection import hashed
from discount_cost_control_strategy import CANDIDATE, RULE, STRATEGY, THRESHOLDS

VERSION="discount-strategy-quality.v1"
NO_EFFECT="NOT_ESTABLISHED"


def evaluate_quality(cases, evidence, invariants, threshold_sensitivity, action_safety):
    """Summarize executed scenarios without granting runtime permissions."""
    if not cases:
        status="NOT_EVALUATED"
    elif any(not row["decisionParity"] for row in cases) or any(value is False for value in invariants.values()):
        status="BLOCKED"
    elif not action_safety or len(cases)<60 or not all(invariants.values()):
        status="PASS_WITH_LIMITATIONS"
        if action_safety is False:
            status="BLOCKED"
    else:
        status="PASS_SYNTHETIC_ONLY"
    return {
        "qualityContractVersion":VERSION,"candidateCode":CANDIDATE,"strategyVersion":STRATEGY,
        "ruleVersion":RULE,"thresholdVersion":THRESHOLDS,"scenarioSetHash":hashed([row["inputHash"] for row in cases]),
        "sourceReportHash":evidence["reportHash"],"checkpointId":evidence["checkpointId"],
        "qualificationHash":evidence["qualificationHash"],
        "expectedDecision":{r["id"]:r["expectedDecision"] for r in cases},
        "actualDecision":{r["id"]:r["actualDecision"] for r in cases},
        "decisionParity":bool(cases) and all(row["decisionParity"] for row in cases),
        "invariantResults":invariants,"thresholdSensitivity":threshold_sensitivity,
        "falseAdmissionRisk":{"syntheticCount":sum(r["actualDecision"]=="DESIGN_ELIGIBLE" and r["expectedDecision"]!="DESIGN_ELIGIBLE" for r in cases),
                              "realRate":"NOT_ESTABLISHED"},
        "falseRejectionRisk":{"syntheticCount":sum(r["actualDecision"]!="DESIGN_ELIGIBLE" and r["expectedDecision"]=="DESIGN_ELIGIBLE" for r in cases),
                              "realRate":"NOT_ESTABLISHED"},
        "actionSafetyStatus":"PASS_READ_ONLY" if action_safety else "NOT_VERIFIED",
        "effectEvidenceStatus":NO_EFFECT,"profitabilityEvidenceStatus":NO_EFFECT,"qualityStatus":status,
        "candidateLifecycle":"DRAFT_CANDIDATE","registrationStatus":"NOT_REGISTERED",
    }
