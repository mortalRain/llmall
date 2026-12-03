"""Reproduce WP54-B cross-language forecast outcome using NEXT53's immutable synthetic input."""
import argparse
import gzip
import hashlib
import json
import sys
from pathlib import Path


def canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.frozen.resolve()))
    import bootstrap  # loads the byte-frozen WP9 bridge
    from contracts import ProposalSnapshot
    from pydantic import ValidationError

    clean = json.loads(gzip.decompress(args.fixture.read_bytes()))
    proposal = clean["proposals"][0]
    snapshot = proposal["snapshot"]
    draft = snapshot["marketingProposal"]
    ProposalSnapshot.model_validate_json(canonical(snapshot))
    draft["expectedEffect"].update(low=10, high=1)
    snapshot["draftDigest"] = digest(draft)
    snapshot["workflowOutput"]["draft"] = draft
    snapshot["stateDigest"] = digest(snapshot["workflowOutput"])
    proposal["snapshotHash"] = digest(snapshot)
    proposal["qualityEvaluation"]["proposal_content_hash"] = proposal["snapshotHash"]
    try:
        ProposalSnapshot.model_validate_json(canonical(snapshot))
    except ValidationError as error:
        native_reason = str(error.errors()[0]["ctx"]["error"])
        assert native_reason == "INVALID_FORECAST_RANGE", native_reason
        python = {"decision":"REJECT", "reason":native_reason}
    else:
        python = {"decision":"ACCEPT"}
    case = {"contract":"marketing-decision-parity.v1-draft", "case":"INVERTED_EFFECT_RANGE",
            "proposalHash":digest(proposal),"python":python,"proposal":proposal,"portfolio":clean["budget"]}
    args.output.write_bytes(canonical(case) + b"\n")
    print(json.dumps({name:case[name] for name in ("contract","case","proposalHash","python")}))


if __name__ == "__main__":
    main()
