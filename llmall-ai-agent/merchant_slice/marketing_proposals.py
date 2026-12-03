"""Derive candidate decisions from published evidence without reopening source data."""
from pathlib import Path
import json
import sys

from business_signals import KEY, bind_guard, eligibility, review_advice
from marketing_contract import EXTENSION, decode
from marketing_projection import hashed, pinned_source


def prepare(report, published_checkpoint, expected_dataset, frozen, *, record=False, replay=None):
    if EXTENSION not in report:
        return {"status":"LEGACY_SIGNAL_EXTENSION_UNAVAILABLE","proposals":[]}
    if (hashed(report) != published_checkpoint["report_hash"]
            or any(published_checkpoint[k] != report[k] for k in ("task_id","run_id","generation_id","fence"))):
        raise ValueError("REPORT_NOT_BOUND_TO_VERIFIED_PUBLICATION")
    base = {k:v for k,v in report.items() if k != EXTENSION}
    projection = decode(base, report[EXTENSION], expected_dataset)
    signal_publication = projection.get(KEY)
    if signal_publication is None:
        return {"status":"LEGACY_SIGNAL_EXTENSION_UNAVAILABLE","proposals":[]}
    signals = {row["binding"]["shopId"]:row for row in signal_publication["stores"]}
    guard_decisions = {sid:eligibility(signal) for sid,signal in signals.items()}

    sys.path.insert(0, str(Path(frozen)))
    from budget import PortfolioBudgetAdvisor
    from strategy import recommend

    manifest = projection["manifest"]
    request = projection["request"]
    rows = projection["stores"]
    contexts = request["storeContexts"]
    # WP10's advisor requires a diagnosis for every participating store. A truly
    # untrusted source has no such record and the whole portfolio stays read-only.
    if any(row["diagnosis"] is None for row in rows):
        return {"status":"DATA_REPAIR","proposals":[]}
    diagnoses = [row["diagnosis"] for row in rows]
    strategies = []
    for row, diagnosis in zip(rows, diagnoses):
        strategy = recommend(diagnosis)
        snapshot = row["wp9Snapshot"]
        if row["status"] != "ELIGIBLE" or guard_decisions[row["shopId"]] != "DEFER_TO_FROZEN":
            strategy["budgetEligible"] = False
        elif snapshot is not None:
            rule = snapshot["ruleValidationResult"]
            strategy.update(nativeProposalMaxCostCents=rule["cost"],
                            nativeDiscountUnitCents=rule["unitDiscount"])
        strategies.append(strategy)
    budget = PortfolioBudgetAdvisor().advise(request,diagnoses,strategies,contexts)
    proposals = []
    for row, strategy in zip(rows, strategies):
        sid = row["shopId"]
        allocation = next(value for value in budget["stores"] if value["shopId"]==sid)
        state = row["status"]
        if state == "ELIGIBLE":
            if not strategy["budgetEligible"]:
                state = "NOT_SUPPORTED"
            elif allocation["fundingCompatibility"] != "WITHIN_SIMULATED_CEILING_NOT_APPROVED":
                state = "REPLAN_REQUIRED"
            else:
                state = "WAITING_APPROVAL"
        guard_status = guard_decisions[sid] if guard_decisions[sid] != "DEFER_TO_FROZEN" else state
        proposals.append(dict(
            shopId=sid, status=state, sourceTaskId=report["task_id"],
            sourceReportHash=published_checkpoint["report_hash"],
            sourceRunId=manifest["runId"], datasetHash=expected_dataset,
            projectionHash=report[EXTENSION]["projectionSha256"],
            snapshotHash=manifest["wp9SnapshotHashes"][sid], metricsHash=manifest["wp10MetricsHashes"][sid],
            strategy=strategy, budget=allocation, snapshot=row["wp9Snapshot"], qualityEvaluation=row["qualityEvaluation"],
            metrics=row["wp10Metrics"], strategyPolicyVersion=request["strategyPolicyVersion"],
            eligibilityGuard=bind_guard(signals[sid], signal_publication["signalPublicationHash"],
                                        published_checkpoint, guard_status, state == "WAITING_APPROVAL"),
            businessSignals=signals[sid], businessAdvice=review_advice(signals[sid]),
            budgetPolicyVersion=request["budgetPolicyVersion"], checkpointId=published_checkpoint.get("checkpoint_id"),
            generationId=report["generation_id"], fence=report["fence"],
            scope="SIMULATION_ONLY", formalApprovalEnabled=False, executionAllowed=False,
            configurationCreated=False, realMarketingWrites=False))
    result = {"status":"SIMULATION_ONLY","budget":budget,"proposals":proposals}
    if replay is not None:
        attach_replay(result, projection, strategies, published_checkpoint["report_hash"],
                      report[EXTENSION]["projectionSha256"], replay)
    for row in proposals:
        if row["status"] != "WAITING_APPROVAL":
            row["eligibilityGuard"]["eligible"] = False
            if row["eligibilityGuard"]["decision"] == "WAITING_APPROVAL":
                row["eligibilityGuard"]["decision"] = row["status"]
    if record:
        record_portfolio(frozen, request, published_checkpoint, rows, result)
    return result


def attach_replay(plan, projection, strategies, report_hash, projection_hash, settings):
    from marketing_model_contract import MarketingModelError, project_input, validate_output
    from marketing_replay_provider import record_verdict, run

    request = project_input(projection, strategies, report_hash, projection_hash)
    outcome = run(request, settings)
    audit = outcome["audit"]
    try:
        advice = validate_output(request, outcome["payload"]) if outcome["payload"] is not None else {}
        failure = audit.get("reason") or "MODEL_REPLAY_UNAVAILABLE"
    except MarketingModelError as error:
        advice, failure = {}, error.code
    if outcome["payload"] is not None:
        record_verdict(settings, audit, bool(advice) and all(
            recommendation["status"] == "MODEL_REPLAYED" for recommendation in advice.values()))

    plan["marketingModelMode"] = "REPLAY"
    for row in plan["proposals"]:
        recommendation = advice.get(row["shopId"])
        if recommendation is None:
            status = {
                "FINISH_length":"MODEL_OUTPUT_TRUNCATED",
                "MODEL_FORMAT_INVALID":"MODEL_OUTPUT_INVALID",
                "RESPONSE_PARSE_INVALID":"MODEL_OUTPUT_INVALID",
                "MODEL_OUTPUT_SCHEMA_INVALID":"MODEL_OUTPUT_INVALID",
            }.get(failure, "MODEL_REVIEW_REQUIRED")
            recommendation = {"status":status,"reason":failure}
        row["modelDecision"] = {**recommendation, "provenance":"REPLAY", "requestId":audit["requestId"]}
        if row["status"] == "WAITING_APPROVAL" and not (
            recommendation["status"] == "MODEL_REPLAYED"
            and recommendation["proposal"]["selectedStrategyType"] == row["strategy"]["selectedStrategyType"]
        ):
            row["status"] = "NO_PROPOSAL"


def record_portfolio(frozen, request, receipt, artifacts, result):
    from portfolio_contract import digest
    from portfolio_repository import PortfolioRepository

    repo = PortfolioRepository(Path(frozen) / "evidence" / "next53-published-proposals.sqlite")
    intent = dict(request=request, storageNamespace=repo.namespace, publication=receipt)
    saved = repo.begin(intent)
    fields = dict(request=request, portfolioRunId=request["portfolioRunId"], portfolioId=request["portfolioId"],
                  portfolioRequestHash=saved["input_hash"], createdAt=saved["created_at"],
                  status="SIMULATION_ONLY", publication=receipt, preparedHash=hashed(result))
    snapshot = dict(fields, portfolioContentHash=digest(fields))
    expected_artifacts = sorted(artifacts, key=lambda row: row["shopId"])

    def verify(candidate, components):
        if candidate != snapshot or sorted(components, key=lambda row: row["shopId"]) != expected_artifacts:
            raise ValueError("PUBLISHED_PORTFOLIO_BINDING")

    repo.analyzing(request["portfolioRunId"])
    repo.save(snapshot, artifacts, verify)
    repo.get(request["portfolioRunId"], verify)


if __name__ == "__main__":
    config = json.loads(Path(sys.argv[1]).read_bytes())
    report, receipt = json.load(sys.stdin)
    if receipt["dataset_hash"] != config["datasetHash"]:
        raise ValueError("MARKETING_DATASET_BINDING")
    mode = config.get("marketingModelMode", "DISABLED")
    if mode not in {"DISABLED", "REPLAY"}:
        raise ValueError("MARKETING_MODEL_MODE_FORBIDDEN")
    replay = config["marketingReplay"] if mode == "REPLAY" else None
    if mode == "REPLAY" and not isinstance(replay, dict):
        raise ValueError("MARKETING_REPLAY_CONFIGURATION_INVALID")
    print(json.dumps(prepare(report, receipt, config["datasetHash"], pinned_source(config),
                             record=mode == "DISABLED", replay=replay),
                     separators=(",", ":")))
