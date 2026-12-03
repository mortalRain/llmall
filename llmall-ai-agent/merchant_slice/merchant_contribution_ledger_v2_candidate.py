"""Synthetic exact-cent experiment. No publisher, database or read-route registration."""
from copy import deepcopy
from functools import partial
from threading import Lock
from types import FunctionType
from uuid import UUID

import merchant_contribution_ledger as v1

VERSION = "merchant-contribution-ledger.v2-candidate"
DATASET = "MERCHANT_UNIT_ECONOMICS_SYNTHETIC_V2_CANDIDATE"
ALLOCATION_POLICY = "source-bound-line-allocation.v1"
CUMULATIVE_FLOOR = "cumulative-floor.v1"
CUMULATIVE_HALF_UP = "cumulative-half-up.v1"
POLICIES = (CUMULATIVE_FLOOR, CUMULATIVE_HALF_UP)
SOURCE_FIELDS = {"id", "sourceRefundId", "orderId", "shopId", "at", "status", "paymentId",
                 "sourceRefundAmountCents", "refundAllocationPolicyVersion", "allocations"}
LINE_FIELDS = {"lineId", "productId", "refundAmountCents"}


def line_allocation_hash(dataset):
    """Bind the original amounts, line identities, source rows and selected allocation version."""
    return v1.digest([{"orderId": order["orderId"], "lines": order["lines"], "refunds": order["refunds"]}
                      for order in dataset["orders"]])


def cumulative_reversal(policy, platform, refunded, paid):
    """Integer-only policy comparison for the approved candidate experiment."""
    v1.require(policy in POLICIES, "SUBSIDY_REVERSAL_POLICY_INVALID")
    platform, refunded, paid = map(v1.amount, (platform, refunded, paid))
    v1.require(paid > 0 and refunded <= paid, "REFUND_EXCEEDS_LINE_PAID")
    q, remainder = divmod(platform * refunded, paid)
    return q + int(policy == CUMULATIVE_HALF_UP and 2 * remainder >= paid)


def _returns(order, items, evidence, refs, refund_dates, cutoff):
    # Match the frozen inventory-credit validation while using V2's source-id + SKU
    # linkage. WP11 still owns the aggregate inventory recovery and margin formula.
    for event in order["returns"]:
        evidence.event("return", event, order, refs)
        sku = event.get("productId")
        refund_date = refund_dates.get((event.get("refundId"), sku))
        v1.require(refund_date is not None, "RETURN_REFUND_MISMATCH")
        v1.require(refund_date <= v1.timestamp(event.get("at")) < cutoff, "RETURN_CUTOFF_OR_TIME")
        item = items[sku]
        quantity = v1.amount(event.get("quantity"))
        item["returnedQty"] += quantity
        v1.require(0 < quantity and item["returnedQty"] <= item["quantity"], "RETURN_QUANTITY_INVALID")
        recovery = v1.amount(event.get("recovery"))
        v1.require(event.get("source") == "SYNTHETIC_WAREHOUSE"
                   and event.get("state") in {"RECOVERED", "UNRECOVERABLE"}, "RETURN_SOURCE_INVALID")
        if event["state"] == "UNRECOVERABLE":
            v1.require(recovery == 0, "UNRECOVERABLE_COST_CREDIT")
        else:
            v1.require(item["unitCOGS"] is not None and recovery <= quantity * item["unitCOGS"],
                       "RETURN_RECOVERY_UNVERIFIED")
        item["recovery"] += recovery


def _apply_exact_refunds(order, items, evidence, refs, paid_at, cutoff, *, policy):
    line_ids = {}
    for line in order["lines"]:
        sku, line_id = line["productId"], line.get("lineId")
        v1.require(type(line_id) is str and bool(line_id) and line_id not in line_ids,
                   "REFUND_LINE_ID_INVALID")
        line_ids[line_id] = sku
        items[sku].pop("refundedBps")
        items[sku].update(lineId=line_id, refundAllocations=[])

    def sequence(row):
        v1.require(type(row) is dict and set(row) == SOURCE_FIELDS
                   and type(row["id"]) is str and bool(row["id"]), "SOURCE_REFUND_SHAPE_INVALID")
        return v1.timestamp(row["at"]), row["id"]

    refund_dates = {}
    for row in sorted(order["refunds"], key=sequence):
        evidence.event("source_refund", row, order, refs)
        source_id = row["sourceRefundId"]
        v1.require(source_id == row["id"], "SOURCE_REFUND_ID_MISMATCH")
        v1.require(row["paymentId"] == order["payment"]["id"] and row["status"] == "SETTLED",
                   "REFUND_PAYMENT_MISMATCH")
        v1.require(row["refundAllocationPolicyVersion"] == ALLOCATION_POLICY, "REFUND_ALLOCATION_POLICY_INVALID")
        at = v1.timestamp(row["at"])
        v1.require(paid_at <= at < cutoff, "REFUND_CUTOFF_OR_TIME")
        source_total = v1.amount(row["sourceRefundAmountCents"])
        v1.require(source_total > 0, "SOURCE_REFUND_AMOUNT_INVALID")
        allocations = row["allocations"]
        v1.require(type(allocations) is list and bool(allocations), "SOURCE_REFUND_ALLOCATION_MISSING")
        by_line = {}
        for part in allocations:
            v1.require(type(part) is dict and set(part) == LINE_FIELDS
                       and type(part["lineId"]) is str and line_ids.get(part["lineId"]) == part["productId"]
                       and part["lineId"] in line_ids, "REFUND_LINE_SCOPE_INVALID")
            line_id = part["lineId"]
            v1.require(line_id not in by_line, "DUPLICATE_REFUND_LINE")
            cents = v1.amount(part["refundAmountCents"])
            v1.require(cents > 0, "REFUND_LINE_AMOUNT_INVALID")
            by_line[line_id] = cents
        v1.require(sum(by_line.values()) == source_total, "SOURCE_REFUND_SUM_MISMATCH")
        for line_id, cents in sorted(by_line.items()):
            sku = line_ids[line_id]
            item = items[sku]
            refunded = item["refund"] + cents
            target = cumulative_reversal(policy, item["platformDiscount"], refunded, item["paid"])
            reversal = target - item["reversal"]
            v1.require(0 <= reversal and target <= item["platformDiscount"], "REVERSAL_NOT_MONOTONIC_OR_BOUNDED")
            item["refundAllocations"].append({
                "sourceRefundId": source_id,
                "sourceRefundAmountCents": source_total,
                "lineId": line_id,
                "productId": sku,
                "refundAmountCents": cents,
                "cumulativeRefundAmountCents": refunded,
                "linePaidBasisCents": item["paid"],
                "platformSubsidyCents": item["platformDiscount"],
                "subsidyReversalCents": reversal,
                "cumulativeSubsidyReversalCents": target,
                "refundNumeratorCents": refunded,
                "refundDenominatorCents": item["paid"],
                "refundAllocationPolicyVersion": ALLOCATION_POLICY,
                "subsidyReversalPolicyVersion": policy,
            })
            item.update(refund=refunded, reversal=target)
            refund_dates[(source_id, sku)] = at
    _returns(order, items, evidence, refs, refund_dates, cutoff)


def _candidate_scope(dataset, anchor):
    v1.require(type(anchor.get("taskId")) is str and type(anchor.get("runId")) is str
               and type(anchor.get("shopId")) is str, "CANDIDATE_RUNTIME_BINDING_INVALID")
    shop = anchor["shopId"]
    v1.require(1 <= len(shop) <= 19 and shop.isascii() and shop.isdecimal()
               and shop[0] != "0" and int(shop) <= (1 << 63) - 1, "CANDIDATE_RUNTIME_BINDING_INVALID")
    try:
        well_formed = all(str(UUID(anchor[key])) == anchor[key] for key in ("taskId", "runId"))
    except ValueError:
        well_formed = False
    v1.require(well_formed and all(dataset.get(key) == anchor[key] for key in ("taskId", "runId", "shopId")),
               "CANDIDATE_RUNTIME_BINDING_INVALID")
    v1.require(anchor.get("datasetHash") == v1.digest(dataset), "DATASET_DIGEST_MISMATCH")
    v1.require(anchor.get("lineAllocationHash") == line_allocation_hash(dataset), "LINE_ALLOCATION_DIGEST_MISMATCH")


def _with_local_globals(function, **bindings):
    # Construct independent function objects over the original accounting code.
    # The historical module's globals and its published API stay untouched.
    return FunctionType(function.__code__, {**function.__globals__, **bindings}, function.__name__,
                        function.__defaults__, function.__closure__)


def calculate(dataset, anchor):
    """An explicit version choice is required. Candidate selection has no default policy."""
    version = anchor.get("ledgerVersion")
    if version == v1.VERSION:
        return v1.build_ledger(dataset, anchor)
    v1.require(version == VERSION, "LEDGER_VERSION_INVALID")
    policy = anchor.get("subsidyReversalPolicyVersion")
    v1.require(policy in POLICIES, "SUBSIDY_REVERSAL_POLICY_INVALID")
    _candidate_scope(dataset, anchor)
    build_order = _with_local_globals(v1.build_order, VERSION=VERSION,
                                     apply_refunds=partial(_apply_exact_refunds, policy=policy))
    build_ledger = _with_local_globals(v1.build_ledger, VERSION=VERSION, DATASET=DATASET,
                                      build_order=build_order)
    return build_ledger(dataset, anchor)


def read_ledger(ledger, authority):
    version = authority.get("ledgerVersion")
    v1.require(version in (v1.VERSION, VERSION) and version == ledger.get("contractVersion"),
               "LEDGER_VERSION_INVALID")
    if version == v1.VERSION:
        return v1.read_current(ledger, authority)
    v1.require(authority.get("ownerCurrent") is True, "OWNER_REQUIRED")
    v1.require(authority.get("subsidyReversalPolicyVersion") in POLICIES, "SUBSIDY_REVERSAL_POLICY_INVALID")
    v1.require(ledger.get("binding") == authority, "STALE_OR_FOREIGN_LEDGER")
    v1.require(ledger.get("ledgerHash") == v1.digest({k: v for k, v in ledger.items() if k != "ledgerHash"}),
               "LEDGER_DIGEST_MISMATCH")
    return ledger


class CandidateReplayJournal:
    """Process-local trial journal. No persistence or production idempotency claim."""
    def __init__(self):
        self._requests = {}
        self._lock = Lock()

    def resolve(self, key, dataset, binding):
        v1.require(type(key) is str and bool(key), "IDEMPOTENCY_KEY_INVALID")
        dataset, binding = deepcopy((dataset, binding))
        fingerprint = v1.digest({"dataset": dataset, "binding": binding})
        with self._lock:
            if key in self._requests:
                previous, result = self._requests[key]
                v1.require(previous == fingerprint, "IDEMPOTENCY_CONFLICT")
            else:
                result = calculate(dataset, binding)
                self._requests[key] = fingerprint, deepcopy(result)
            return deepcopy(result)
