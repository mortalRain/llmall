"""Build the isolated, report-bound marketing projection using sealed WP9/WP10 code.

Run only as a separate checkpoint-broker child so historical module imports cannot
alter the broker module namespace. No network or provider is needed.
"""
from datetime import date, datetime, timedelta, timezone
import base64
import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys
from uuid import UUID

VERSION = "NEXT53-SYNTHETIC-V1"
CONTRACT = "merchant-marketing-evidence.v1"
ZONE = timezone(timedelta(hours=8))  # Fixed offset for the 2026 fixture.
MAX_EXPANDED = 2_000_000
MAX_CAPSULE = 205_000


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def hashed(value):
    return sha256(canonical(value)).hexdigest()


def make_capsule(payload):
    raw = canonical(payload)
    if len(raw) > MAX_EXPANDED:
        raise ValueError("MARKETING_PROJECTION_TOO_LARGE")
    encoded = base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii")
    if len(encoded) > MAX_CAPSULE:
        raise ValueError("MARKETING_CAPSULE_TOO_LARGE")
    return encoded


def build(report, dataset_file, expected_hash, frozen, scratch, evaluated_at, *, with_signals=False):
    sys.path.insert(0, str(frozen))
    from bootstrap import legacy, BusinessDataAdapter, dataset_hash, validate_dataset
    from contracts import ProposalSnapshot
    from diagnosis import diagnose, inherit_quality
    from portfolio_contract import normalize, METRIC_POLICY
    from strategy import recommend


    from business_signals import KEY, eligibility, generate, published

    ds = json.loads(dataset_file.read_bytes())
    if (dataset_hash(ds) != expected_hash or ds["meta"]["datasetHash"] != expected_hash
            or ds["configuration"].get("fixtureVersion") != VERSION
            or ds["meta"].get("fixtureVersion") != VERSION
            or any(ds["configuration"].get(k) != v for k, v in
                   {"sourceType":"SYNTHETIC","environment":"ISOLATED","scope":"SIMULATION_ONLY"}.items())):
        raise ValueError("MARKETING_DATASET_BINDING")
    shop_ids = [item["shop_id"] for item in report["shops"]]
    if not 2 <= len(shop_ids) <= 3 or len(set(shop_ids)) != len(shop_ids):
        raise ValueError("PORTFOLIO_REQUIRES_TWO_TO_THREE_STORES")
    current_from, current_to = map(date.fromisoformat, (report["start"], report["end"]))
    if current_to - current_from != timedelta(days=7):
        raise ValueError("MARKETING_WINDOW_INVALID")
    previous_from = current_from - timedelta(days=7)
    ctx = [
        dict(shopId=sid, industryGroup="CONTROLLED_PACKAGE_V1", industryBasis="SYNTHETIC_DECLARATION",
             businessDays=7, businessDayBasis="CONTROLLED_SYNTHETIC_CALENDAR", windowStart=report["start"],
             windowEnd=report["end"], timezone="Asia/Shanghai", metricBasis="WP9_CREATION_COHORT_V1",
             sourceType="SYNTHETIC", budgetCapCents=2000)
        for sid in shop_ids
    ]
    run = str(UUID(report["run_id"]))
    req = normalize(dict(portfolioId="wp53-" + run, portfolioRunId=run, storeIds=shop_ids,
                         windowStart=report["start"], windowEnd=report["end"], timezone="Asia/Shanghai",
                         portfolioBudgetCents=ds["configuration"]["portfolioBudgetCents"],
                         scenarioId="A", metricPolicyVersion="portfolio-metrics.v1",
                         strategyPolicyVersion="portfolio-strategy.v1", budgetPolicyVersion="portfolio-budget.v1",
                         evaluationAt=evaluated_at, storeContexts=ctx))

    class Source:
        def load(self):
            return ds

    signal_rows = []
    signal_manifest = dict(taskId=report["task_id"], runId=run,
                           generationId=report["generation_id"], fence=report["fence"],
                           shopIds=shop_ids, source={
                               "datasetHash":expected_hash, "previousWindowStart":str(previous_from),
                               "previousWindowEnd":report["start"], "windowStart":report["start"],
                               "windowEnd":report["end"]})

    integrity = validate_dataset(ds)
    parent_shops = {row["id"]:row["shopId"] for row in ds["records"]["orders"]}
    foreign_refunds = [row["id"] for row in ds["records"]["synthetic_refund_event"]
                       if parent_shops.get(row["orderId"]) != row["shopId"]]
    if foreign_refunds:
        integrity = dict(integrity, status="BLOCKED", issues=[*integrity["issues"],
            {"code":"REFUND_SHOP_BINDING_MISMATCH","entity":"synthetic_refund_event",
             "sourceRecordIds": [f"SYNTH:synthetic_refund_event:{row}" for row in foreign_refunds[:10]]}])
    stores = []
    run_root = scratch / run
    run_root.mkdir(parents=False, exist_ok=False)
    agent_root = run_root / "agent"
    for sid in shop_ids:
        if integrity["status"] == "BLOCKED":
            if with_signals:
                signal_rows.append(generate(ds, signal_manifest, sid, None, None))
            stores.append(dict(shopId=sid, status="DATA_REPAIR", issues=integrity["issues"][:20],
                               diagnosis=None, wp9Snapshot=None, wp10Metrics=None, qualityEvaluation=None))
            continue
        item = BusinessDataAdapter(Source()).read(sid, window_start=report["start"], window_end=report["end"])
        diagnosis = diagnose(dict(shopId=sid, data=item, sourceObservations=[], datasetHash=expected_hash), req)
        metrics = diagnosis["metricSnapshot"]
        decision = "DEFER_TO_FROZEN"
        if with_signals:
            signal = generate(ds, signal_manifest, sid, metrics, diagnosis)
            signal_rows.append(signal)
            decision = eligibility(signal)
        if metrics["quality"]["status"] == "BLOCKED":
            stores.append(dict(shopId=sid, status="DATA_REPAIR", issues=metrics["quality"]["issues"],
                               diagnosis=diagnosis, wp9Snapshot=None, wp10Metrics=metrics, qualityEvaluation=None))
            continue
        counts = [metrics["periods"][p]["paidOrderCount"]["value"] for p in ("previous", "current")]
        if any(type(n) is not int or n < METRIC_POLICY["minimumPaidSamples"] for n in counts):
            stores.append(dict(shopId=sid, status="COLLECT_EVIDENCE", diagnosis=diagnosis,
                               wp9Snapshot=None, wp10Metrics=metrics, qualityEvaluation=None))
            continue
        if with_signals and decision in {"COLLECT_EVIDENCE", "DATA_REPAIR"}:
            stores.append(dict(shopId=sid, status=decision, diagnosis=diagnosis, wp9Snapshot=None,
                               wp10Metrics=metrics, qualityEvaluation=None))
            continue
        selection = recommend(diagnosis)
        if not selection["budgetEligible"] or decision in {"REVIEW_REQUIRED", "NO_PROPOSAL"}:
            stores.append(dict(shopId=sid, status="NO_PROPOSAL", diagnosis=diagnosis,
                               wp9Snapshot=None, wp10Metrics=metrics, qualityEvaluation=None))
            continue
        key = "wp53-" + UUID(run).hex + "-" + sid
        raw = item["raw"]
        result = legacy.Coordinator(agent_root, trusted_shop=sid).run(dict(
            goal="提高已支付订单转化", shopId=sid, fixtureId=raw["fixtureId"], requestKey=key,
            dataWindow=item["requestedWindow"], metricsInput=raw))
        db = agent_root / "proposal_store.sqlite"
        snapshot = legacy.ProposalQueryService(db, allowed_shops=[sid]).detail(result["proposalId"])["snapshot"]
        ProposalSnapshot.model_validate_json(canonical(snapshot))
        eval_result = legacy.QualityService(db, allowed_shops=[sid]).evaluate(
            result["proposalId"], "eval-" + key, evaluated_at=evaluated_at,
            evaluator_version="quality-evaluator.wp9.v1", source_observation=None)
        inherit_quality(diagnosis, eval_result["result_status"])
        stores.append(dict(shopId=sid, status="DATA_REPAIR" if diagnosis["evidenceStatus"] == "BLOCKED" else "ELIGIBLE",
                           diagnosis=diagnosis, wp9Snapshot=snapshot, wp10Metrics=metrics, qualityEvaluation=eval_result))

    snapshot_hashes = {row["shopId"]: hashed(row["wp9Snapshot"]) for row in stores}
    metrics_hashes = {row["shopId"]: hashed(row["wp10Metrics"]) for row in stores}
    source = {
        "fixtureVersion":VERSION, "sourceType":"SYNTHETIC", "environment":"ISOLATED",
        "scope":"SIMULATION_ONLY", "datasetHash":expected_hash, "asOf":evaluated_at,
        "timezone":"Asia/Shanghai", "windowStart":str(current_from), "windowEnd":str(current_to),
        "previousWindowStart":str(previous_from), "previousWindowEnd":str(current_from),
        "portfolioBudgetCents":req["portfolioBudgetCents"],
        "approximate":False, "coverage":{row["shopId"]:row["status"] for row in stores},
    }
    manifest = dict(version=CONTRACT, source=source, taskId=report["task_id"], runId=run,
                    generationId=report["generation_id"], fence=report["fence"], shopIds=shop_ids,
                    wp9SnapshotHashes=snapshot_hashes, wp10MetricsHashes=metrics_hashes,
                    baseReportSha256=hashed(report))
    payload = dict(manifest=manifest, request=req, stores=stores)
    if with_signals:
        payload[KEY] = published(manifest, signal_rows)
    if with_signals and "voucherResearch" in ds["configuration"]:
        from voucher_cost_ledger import KEY as LEDGERS, binding, build as reconcile
        payload[LEDGERS] = [reconcile(ds, binding(manifest, sid)) for sid in shop_ids]
    return dict(manifest=manifest, projectionSha256=hashed(payload), encoding="gzip-base64",
                payload=make_capsule(payload))


def pinned_source(config):
    source = Path(config["source"]).resolve(strict=True)
    source_hashes = config["sourceHashes"]
    actual_files = {str(file.relative_to(source).as_posix()):file for file in source.rglob("*")
                    if file.is_file() and file.suffix in {".py", ".sql"}}
    if set(actual_files) != set(source_hashes) or any(
        not file.resolve().is_relative_to(source)
        or sha256(file.read_bytes()).hexdigest() != source_hashes[name]
        for name,file in actual_files.items()
    ):
        raise ValueError("MARKETING_FROZEN_SOURCE_MISMATCH")
    return source


def main():
    config = json.loads(Path(sys.argv[1]).read_bytes())
    data = Path(config["dataset"]).resolve(strict=True)
    source = pinned_source(config)
    evidence = Path(config["scratch"]).resolve(strict=True)
    report = json.load(sys.stdin)
    print(json.dumps(build(report, data, config["datasetHash"], source, evidence,
                           datetime.now(ZONE).isoformat(), with_signals=True), separators=(",", ":")))


if __name__ == "__main__":
    main()
