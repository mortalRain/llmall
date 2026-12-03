"""Generate and validate isolated forecast cases with sealed WP9 ProposalSnapshot."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import sys

from reproduce_marketing_parity import canonical, digest


def cases(baseline):
    variants = [
        ("INCREASING", {"low": 2, "high": 12}, ()),
        ("EQUAL", {"low": 8, "high": 8}, ()),
        ("ZERO_AND_MAX", {"low": 0, "high": 1000}, ()),
        ("BOTH_NULL", {"low": None, "high": None}, ()),
        ("ONE_NULL", {"low": None, "high": 8}, ()),
        ("MISSING_LOW", {"high": 9}, ("low",)),
        ("NEGATIVE", {"low": -1, "high": 3}, ()),
        ("HIGH_ABOVE_MAX", {"low": 2, "high": 1001}, ()),
        ("DECIMAL", {"low": 1.25, "high": 4}, ()),
        ("DECIMAL_WHOLE", {"low": 1.0, "high": 3}, ()),
        ("NUMERIC_STRING", {"low": "3", "high": 4}, ()),
        ("BOOLEAN", {"low": True, "high": 4}, ()),
        ("HUGE_INTEGER", {"low": 18446744073709551616, "high": 4}, ()),
        ("BAD_KIND", {"kind": "OBSERVED_FACT"}, ()),
        ("BAD_METRIC", {"metric": "GMV"}, ()),
        ("BAD_VALIDATION_STATUS", {"validationStatus": "VERIFIED"}, ()),
        ("EXTRA_FIELD", {"units": "ORDERS"}, ()),
        ("SHAPE_ERROR_PRECEDES_RELATION", {"low": 10, "high": 1, "validationStatus": "VERIFIED"}, ()),
        ("FIRST_SCHEMA_ERROR", {"metric": None, "high": 1001}, ("low",)),
    ]
    for index, (case_id, updates, missing) in enumerate(variants):
        yield prepare(baseline, index, case_id, updates, missing)
    yield prepare(baseline, 0, "EMPTY_EFFECT", {}, (), replace={})
    yield prepare(baseline, 1, "NULL_EFFECT", {}, (), replace=None)
    yield prepare(baseline, 2, "MISSING_EFFECT", {}, (), omit=True)


DEFAULT = object()


def prepare(baseline, index, case_id, changes, missing, *, replace=DEFAULT, omit=False):
    proposal = deepcopy(baseline["proposals"][index % len(baseline["proposals"])])
    snapshot = proposal["snapshot"]
    draft = snapshot["marketingProposal"]
    if omit:
        draft.pop("expectedEffect")
    elif replace is not DEFAULT:
        draft["expectedEffect"] = replace
    else:
        draft["expectedEffect"].update(changes)
        for name in missing:
            draft["expectedEffect"].pop(name)
    snapshot["draftDigest"] = digest(draft)
    snapshot["workflowOutput"]["draft"] = draft
    snapshot["stateDigest"] = digest(snapshot["workflowOutput"])
    proposal["snapshotHash"] = digest(snapshot)
    proposal["qualityEvaluation"]["proposal_content_hash"] = proposal["snapshotHash"]
    return {
        "caseId": case_id,
        "fixtureVersion": "NEXT53-SYNTHETIC-V1",
        "contractVersion": "marketing-decision-parity.v1",
        "proposalHash": digest(proposal),
        "inputHash": digest({"proposal": proposal, "portfolio": baseline["budget"]}),
        "proposal": proposal,
        "portfolio": baseline["budget"],
    }


def validation(row, model, validation_error):
    binding = {name:row[name] for name in ("caseId", "fixtureVersion", "contractVersion", "proposalHash", "inputHash")}
    assert digest({"proposal": row["proposal"], "portfolio": row["portfolio"]}) == row["inputHash"]
    assert digest(row["proposal"]) == row["proposalHash"]
    try:
        model.model_validate_json(canonical(row["proposal"]["snapshot"]))
    except validation_error as error:
        issue = error.errors()[0]
        reason = str(issue.get("ctx", {}).get("error") or issue["type"])
        return {**binding, "pythonDecision": "REJECT", "pythonReason": reason, "pythonField": list(issue["loc"])}
    return {**binding, "pythonDecision": "ACCEPT", "pythonReason": "RULE_ACCEPTED"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--witness", type=Path, required=True)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--reverse", action="store_true")
    args = parser.parse_args()

    sys.path.insert(0, str(args.frozen.resolve()))
    import bootstrap  # pins the original WP9 bridge imports
    from contracts import ProposalSnapshot
    from pydantic import ValidationError

    baseline = json.loads(gzip.decompress(args.fixture.read_bytes()))
    for proposal in baseline["proposals"]:
        ProposalSnapshot.model_validate_json(canonical(proposal["snapshot"]))
    items = list(cases(baseline))
    witness = json.loads(args.witness.read_bytes())
    items.append({
        "caseId": witness["case"], "fixtureVersion": "NEXT53-SYNTHETIC-V1",
        "contractVersion": "marketing-decision-parity.v1", "proposalHash": witness["proposalHash"],
        "inputHash": digest({"proposal": witness["proposal"], "portfolio": witness["portfolio"]}),
        "proposal": witness["proposal"], "portfolio": witness["portfolio"],
    })
    assert len({item["inputHash"] for item in items}) == len(items)
    raw = canonical(items) + b"\n"
    if args.inputs.exists():
        assert args.inputs.read_bytes() == raw
    else:
        args.inputs.write_bytes(raw)
    rows = json.loads(raw)
    order = reversed(rows) if args.reverse else rows
    results = [validation(row, ProposalSnapshot, ValidationError) for row in order]
    for result in results:
        result["testTimestamp"] = datetime.now(timezone.utc).isoformat()
    args.results.write_bytes(canonical(results) + b"\n")


if __name__ == "__main__":
    main()
