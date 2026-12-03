"""Verify a run-scoped synthetic source then delegate accounting to WP11."""
from collections import defaultdict
from uuid import UUID

from merchant_contribution_ledger import DATASET, SCOPE, VERSION, build_ledger, digest, require

CONTRACT="synthetic-financial-evidence-source.v1"
HASH_FIELDS={
    "orderSnapshotHash":lambda o:[o["orderId"],o["shopId"],o["currency"],o["unit"],
                                   [{k:v for k,v in line.items() if k!="cost"} for line in o["lines"]]],
    "paymentSnapshotHash":lambda o:o["payment"],
    "refundSnapshotHash":lambda o:o["refunds"],
    "discountSnapshotHash":lambda o:o["voucher"],
    "subsidySnapshotHash":lambda o:(o["voucher"] or {}).get("settlement"),
    "cogsSnapshotHash":lambda o:[line.get("cost") for line in o["lines"]],
}

def feed_hashes(dataset):
    return {name:digest([extract(order) for order in dataset["orders"]]) for name,extract in HASH_FIELDS.items()}


class SyntheticContributionLedgerBuilder:
    def verify(self, supplied, receipt, shop):
        manifest=supplied["manifest"]
        dataset=supplied["dataset"]
        require(manifest["contractVersion"]==CONTRACT and manifest["scope"]==dataset["scope"]==SCOPE,
                "SOURCE_SCOPE_INVALID")
        for key in ("taskId","runId"):
            require(str(UUID(manifest[key]))==receipt[key]==manifest[key],"SOURCE_RUNTIME_MISMATCH")
        require(manifest["shopId"]==str(shop) and str(shop) in receipt["shops"],"SOURCE_SHOP_MISMATCH")
        require(manifest["operatingDatasetHash"]==receipt["datasetHash"],"SOURCE_OPERATING_HASH_MISMATCH")
        require(manifest["datasetHash"]==digest(dataset),"SOURCE_DATASET_DIGEST_MISMATCH")
        require(manifest["datasetId"]==f"wp14:{receipt['taskId']}:{receipt['runId']}:{shop}","SOURCE_DATASET_ID_MISMATCH")
        require(dataset["taskId"]==manifest["taskId"] and dataset["runId"]==manifest["runId"] and
                dataset["shopId"]==manifest["shopId"],"DATASET_RUNTIME_MISMATCH")
        require(feed_hashes(dataset)=={key:manifest[key] for key in HASH_FIELDS},"SOURCE_FEED_DIGEST_MISMATCH")
        require(bool(dataset["orders"]),"SOURCE_ORDERS_MISSING")
        require(all(order["shopId"]==str(shop) for order in dataset["orders"]),"SOURCE_SHOP_MISMATCH")
        return manifest,dataset

    def build(self,supplied,receipt,shop,review_version,*,bundle_hash=None):
        manifest,dataset=self.verify(supplied,receipt,shop)
        provenance = {} if bundle_hash is None else {
            "financialEvidenceBundleHash":bundle_hash, "lineAllocationHash":manifest["lineAllocationHash"]
        }
        return build_ledger(dataset,{**provenance,
            "taskId":receipt["taskId"],"runId":receipt["runId"],"shopId":str(shop),
            "reportHash":receipt["reportHash"],"checkpointId":receipt["checkpointId"],
            "reportVersion":receipt["fence"],"generationId":receipt["generationId"],"fence":receipt["fence"],
            # WP11 requires a positive ledger review version. Store the unreviewed
            # report's actual zero in the publication metadata, not in this schema.
            "reviewVersion":max(1,review_version),"actualReviewVersion":review_version,"ownerCurrent":True,
            "observedThrough":manifest["observedThrough"],"windows":manifest["observedWindow"],
            "ledgerVersion":VERSION,"datasetHash":manifest["datasetHash"],"datasetId":manifest["datasetId"],
            "operatingDatasetHash":manifest["operatingDatasetHash"],
        })


def verify_operating_orders(supplied,operating_ledger):
    """Tie the explicit finance fixture to the report's raw checkout and refund facts."""
    require(operating_ledger["reconciliationStatus"]=="RECONCILED","OPERATING_LEDGER_NOT_RECONCILED")
    manifest=supplied["manifest"]
    require(operating_ledger["shopId"]==manifest["shopId"] and operating_ledger["datasetHash"]==manifest["operatingDatasetHash"],
            "OPERATING_LEDGER_BINDING")
    require([operating_ledger["previousWindow"],operating_ledger["currentWindow"]]==manifest["observedWindow"],
            "OPERATING_WINDOW_MISMATCH")
    expected={str(row["orderId"]):row for window in operating_ledger["windows"].values() for row in window["orders"]}
    orders=supplied["dataset"]["orders"]
    require(len(expected)==len(orders) and set(expected)=={row["orderId"] for row in orders},"OPERATING_ORDER_SET_MISMATCH")
    for order in orders:
        row=expected[order["orderId"]]
        gross=sum(line["unitGross"]*line["quantity"] for line in order["lines"])
        require(gross==row["grossBeforeDiscountCents"] and order["payment"]["amount"]==row["paidAmountCents"]
                and order["payment"]["at"]==row["paidAt"],"OPERATING_PAYMENT_MISMATCH")
        require((order.get("voucher") or {}).get("actualDiscount",0)==row["actualDiscountCents"],
                "OPERATING_DISCOUNT_MISMATCH")
        expected_refunds=sorted((r["refundAt"],r["amountCents"]) for r in row["refunds"])
        require(sorted((r["at"],r["amount"]) for r in order["refunds"])==expected_refunds,
                "OPERATING_REFUND_MISMATCH")
