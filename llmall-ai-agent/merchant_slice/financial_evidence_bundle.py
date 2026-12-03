"""Versioned six-shop financial evidence, independent of the frozen WP10 portfolio."""
import base64
import gzip
from io import BytesIO
import json
import re
from uuid import UUID

from marketing_projection import MAX_CAPSULE, MAX_EXPANDED, hashed, make_capsule
from voucher_cost_ledger import build as build_voucher_ledger, verify as verify_voucher_ledger

CONTRACT = "wp15-financial-bundle.v1"
KEY = "financialEvidence"
SHOPS = ("707", "708", "709", "717", "718", "719")
HEX = re.compile("[a-f0-9]{64}")
HASH_FIELDS = ("datasetHash", "lineAllocationHash", "originalWp7DatasetHash")
IDENTITY = {"taskId": "task_id", "runId": "run_id", "generationId": "generation_id", "fence": "fence"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def bundle(task, run, operating_hash, manifests):
    require(str(UUID(task)) == task and str(UUID(run)) == run and HEX.fullmatch(operating_hash),
            "FINANCIAL_BUNDLE_IDENTITY")
    by_shop = {row["shopId"]: row for row in manifests}
    require(len(manifests) == len(SHOPS) and set(by_shop) == set(SHOPS), "FINANCIAL_BUNDLE_SHOPS")
    sources = []
    for shop in SHOPS:
        row = by_shop[shop]
        require((row["taskId"], row["runId"], row["operatingDatasetHash"]) == (task, run, operating_hash)
                and all(isinstance(row[k], str) and HEX.fullmatch(row[k]) for k in HASH_FIELDS),
                "FINANCIAL_BUNDLE_SOURCE")
        sources.append({"shopId": shop, **{key: row[key] for key in HASH_FIELDS}})
    require(len({row["datasetHash"] for row in sources}) == len(SHOPS), "FINANCIAL_BUNDLE_DUPLICATE_DATASET")
    return hashed({"contractVersion": CONTRACT, "taskId": task, "runId": run, "datasetHash": operating_hash, "sources": sources})


def metadata(report, binding):
    require(binding["financialEvidenceContract"] == CONTRACT
            and binding["shopIds"] == [r["shop_id"] for r in report["shops"]] == list(SHOPS)
            and all(binding[field] == report[wire] for field, wire in IDENTITY.items())
            and all(HEX.fullmatch(binding[k]) for k in ("financialEvidenceBundleHash", "datasetHash")),
            "FINANCIAL_REPORT_BINDING")
    return {"contractVersion": CONTRACT, **{field: binding[field] for field in IDENTITY},
            "scope": "SYNTHETIC_ONLY", "financialEvidenceBundleHash": binding["financialEvidenceBundleHash"],
            "datasetHash": binding["datasetHash"], "shopIds": list(SHOPS), "baseReportSha256": hashed(report)}


def proof_binding(report, meta, shop, original):
    from datetime import date, timedelta
    start = date.fromisoformat(report["start"])
    end = date.fromisoformat(report["end"])
    require(end - start == timedelta(days=7), "FINANCIAL_OPERATING_WINDOW")
    return {**{field: meta[field] for field in IDENTITY},
            "shopId": shop, "datasetHash": meta["datasetHash"], "originalWp7DatasetHash": original,
            "previousWindow": [str(start - timedelta(days=7)), str(start)],
            "currentWindow": [str(start), str(end)]}


def build_extension(report, binding, data):
    meta = metadata(report, binding)
    configuration = data["configuration"]
    original = configuration["wp7DatasetHashes"]
    operating_hash = hashed({k: data[k] for k in ("configuration", "records")})
    require(operating_hash == data["meta"]["datasetHash"] == meta["datasetHash"]
            and original == data["meta"]["wp7DatasetHashes"] and set(original) == set(SHOPS)
            and all(HEX.fullmatch(value) for value in original.values())
            and all(configuration[k] == v for k, v in (("sourceType", "SYNTHETIC"), ("scope", "SIMULATION_ONLY"),
                                                        ("environment", "ISOLATED"))), "FINANCIAL_OPERATING_DIGEST")
    proof = [build_voucher_ledger(data, proof_binding(report, meta, shop, original[shop])) for shop in SHOPS]
    payload = {"operatingProofs": proof, "originalWp7DatasetHashes": original}
    return {**meta, "projectionSha256": hashed(payload), "encoding": "gzip-base64", "payload": make_capsule(payload)}


def decode_extension(report, extension, binding):
    expected = metadata(report, binding)
    require(set(extension) == {*expected, "projectionSha256", "encoding", "payload"}
            and all(extension[key] == value for key, value in expected.items())
            and extension["encoding"] == "gzip-base64", "FINANCIAL_EXTENSION_BINDING")
    port = extension["payload"]
    require(isinstance(port, str) and len(port) <= MAX_CAPSULE, "FINANCIAL_EXTENSION_SIZE")
    with gzip.GzipFile(fileobj=BytesIO(base64.b64decode(port, validate=True))) as stream:
        raw = stream.read(MAX_EXPANDED + 1)
    require(len(raw) <= MAX_EXPANDED, "FINANCIAL_EXTENSION_SIZE")
    payload = json.loads(raw)
    require(hashed(payload) == extension["projectionSha256"], "FINANCIAL_EXTENSION_DIGEST")
    receipts = payload["operatingProofs"]
    original = payload["originalWp7DatasetHashes"]
    require(set(original) == set(SHOPS) and all(HEX.fullmatch(value) for value in original.values())
            and [row["shopId"] for row in receipts] == list(SHOPS), "FINANCIAL_PROOF_SCOPE")
    for row in receipts:
        verify_voucher_ledger(row, proof_binding(report, expected, row["shopId"], original[row["shopId"]]))
    return receipts
