"""Bounded wire contract for the immutable first-run marketing evidence."""
from datetime import date, timedelta
import base64
import gzip
from hashlib import sha256
from io import BytesIO
import json
import re

from marketing_projection import canonical, hashed, VERSION, CONTRACT, MAX_CAPSULE, MAX_EXPANDED

EXTENSION = "marketingEvidence"
HEX = re.compile(r"[a-f0-9]{64}")


def decode(report, extension, expected_dataset):
    if set(extension) != {"manifest","encoding","projectionSha256","payload"} or extension["encoding"] != "gzip-base64":
        raise ValueError("MARKETING_ENCODING")
    manifest = extension["manifest"]
    port = extension["payload"]
    if type(port) is not str or len(port) > MAX_CAPSULE:
        raise ValueError("MARKETING_SIZE")
    with gzip.GzipFile(fileobj=BytesIO(base64.b64decode(port, validate=True))) as stream:
        raw = stream.read(MAX_EXPANDED + 1)
    if len(raw) > MAX_EXPANDED or sha256(raw).hexdigest() != extension["projectionSha256"]:
        raise ValueError("MARKETING_PROJECTION_HASH")
    value = json.loads(raw)
    source = manifest["source"]
    shops = [s["shop_id"] for s in report["shops"]]
    if (value["manifest"] != manifest or manifest["version"] != CONTRACT
            or manifest["shopIds"] != shops or manifest["baseReportSha256"] != hashed(report)
            or any(manifest[k] != report[v] for k,v in (("taskId","task_id"),("runId","run_id"),("generationId","generation_id"),("fence","fence")))
            or [r["shopId"] for r in value["stores"]] != shops):
        raise ValueError("MARKETING_REPORT_BINDING")
    if (not HEX.fullmatch(expected_dataset) or source["datasetHash"] != expected_dataset
            or source["fixtureVersion"] != VERSION or source["sourceType"] != "SYNTHETIC"
            or source["environment"] != "ISOLATED" or source["scope"] != "SIMULATION_ONLY"
            or source["timezone"] != "Asia/Shanghai" or source["windowStart"] != report["start"]
            or source["windowEnd"] != report["end"] or source["previousWindowEnd"] != report["start"]
            or date.fromisoformat(source["previousWindowStart"]) + timedelta(days=7) != date.fromisoformat(report["start"])):
        raise ValueError("MARKETING_SOURCE_BINDING")
    request = value["request"]
    contexts = request["storeContexts"]
    if ([c["shopId"] for c in contexts] != shops or request["storeIds"] != shops
            or request["portfolioRunId"] != report["run_id"]
            or request["windowStart"] != report["start"] or request["windowEnd"] != report["end"]
            or request["timezone"] != "Asia/Shanghai" or request["evaluationAt"] != source["asOf"]
            or request["metricPolicyVersion"] != "portfolio-metrics.v1"
            or request["strategyPolicyVersion"] != "portfolio-strategy.v1"
            or request["budgetPolicyVersion"] != "portfolio-budget.v1"
            or request["portfolioBudgetCents"] != source["portfolioBudgetCents"]
            or any(c["windowStart"] != report["start"] or c["windowEnd"] != report["end"]
                   or c["timezone"] != "Asia/Shanghai" or c["budgetCapCents"] != 2000
                   or c["metricBasis"] != "WP9_CREATION_COHORT_V1" or c["sourceType"] != "SYNTHETIC"
                   for c in contexts)):
        raise ValueError("MARKETING_PORTFOLIO_BINDING")
    for row in value["stores"]:
        sid = row["shopId"]
        snapshot, metrics = row["wp9Snapshot"], row["wp10Metrics"]
        if (hashed(snapshot) != manifest["wp9SnapshotHashes"][sid]
                or hashed(metrics) != manifest["wp10MetricsHashes"][sid]):
            raise ValueError("MARKETING_COMPONENT_HASH")
        if metrics is not None and (metrics["datasetHash"] != expected_dataset or metrics["shopId"] != sid):
            raise ValueError("MARKETING_STORE_BINDING")
        if snapshot is not None and (snapshot["shopId"] != sid
                or snapshot["analysisResult"]["businessMetrics"] != metrics):
            raise ValueError("MARKETING_SNAPSHOT_BINDING")
        diagnosis, evaluation = row["diagnosis"], row["qualityEvaluation"]
        if diagnosis is not None and (diagnosis["shopId"] != sid or diagnosis["datasetHash"] != expected_dataset
                                      or diagnosis["metricSnapshot"] != metrics):
            raise ValueError("MARKETING_DIAGNOSIS_BINDING")
        if evaluation is not None and (snapshot is None or evaluation["shop_id"] != sid
                or evaluation["proposal_id"] != snapshot["proposalId"]
                or evaluation["proposal_content_hash"] != hashed(snapshot)
                or evaluation["evidence_digest"] != snapshot["evidenceDigest"]):
            raise ValueError("MARKETING_EVALUATION_BINDING")
        status = row["status"]
        if status != source["coverage"][sid] or status not in {"ELIGIBLE","COLLECT_EVIDENCE","DATA_REPAIR","NO_PROPOSAL"}:
            raise ValueError("MARKETING_STATUS_BINDING")
        if status == "ELIGIBLE":
            if (snapshot is None or metrics is None or evaluation is None or diagnosis is None
                    or evaluation["result_status"] == "BLOCKED" or diagnosis["evidenceStatus"] == "BLOCKED"
                    or diagnosis["sampleAdequate"] is not True or metrics["quality"]["status"] == "BLOCKED"):
                raise ValueError("MARKETING_ELIGIBILITY_WITHOUT_PROOF")
            for period in ("previous", "current"):
                count = metrics["periods"][period]["paidOrderCount"]["value"]
                if type(count) is not int or count < 30:
                    raise ValueError("MARKETING_SAMPLE_THRESHOLD")
    from business_signals import KEY, validate_projection

    if KEY in value:
        validate_projection(value)
    from voucher_cost_ledger import KEY as LEDGERS, verify_projection
    if LEDGERS in value:
        verify_projection(value)
    return value
