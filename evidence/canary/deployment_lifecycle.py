"""Pure offline trace model. It contains no runtime, storage or transport adapters."""
from enum import Enum


class State(Enum):
    UNENROLLED = "UNENROLLED"
    ENROLLED = "ENROLLED"
    REVIEW_APPROVED = "REVIEW_APPROVED"
    USER_APPROVED = "USER_APPROVED"
    PREFLIGHT_VALIDATED = "PREFLIGHT_VALIDATED"
    CLAIMED_UNKNOWN_COST = "CLAIMED_UNKNOWN_COST"
    LIVE_REQUEST_01 = "LIVE_REQUEST_01"
    LIVE_REQUEST_02 = "LIVE_REQUEST_02"
    RESULT_RECONCILIATION = "RESULT_RECONCILIATION"
    UNKNOWN_COST = "UNKNOWN_COST"


class TransitionRejected(ValueError):
    pass


_ALLOWED = {
    (State.UNENROLLED, "ENROLL_FIXTURE"): State.ENROLLED,
    (State.ENROLLED, "REVIEW_MATCHED"): State.REVIEW_APPROVED,
    (State.REVIEW_APPROVED, "USER_HMAC_VERIFIED"): State.USER_APPROVED,
    (State.USER_APPROVED, "PREFLIGHT_VALIDATED"): State.PREFLIGHT_VALIDATED,
    (State.PREFLIGHT_VALIDATED, "DURABLE_CLAIM_FIXTURE"): State.CLAIMED_UNKNOWN_COST,
    (State.CLAIMED_UNKNOWN_COST, "SIMULATE_REQUEST_01"): State.LIVE_REQUEST_01,
    (State.LIVE_REQUEST_01, "SIMULATE_VERIFIED_REQUEST_02"): State.LIVE_REQUEST_02,
    (State.LIVE_REQUEST_02, "RECONCILE_FIXTURE"): State.RESULT_RECONCILIATION,
}
_SPENT = {State.CLAIMED_UNKNOWN_COST, State.LIVE_REQUEST_01, State.LIVE_REQUEST_02}


def transition(state, event):
    if event == "DRY_RUN":
        return state
    if event in {"APPROVAL_INVALID", "APPROVAL_EXPIRED"} and state in {
        State.ENROLLED, State.REVIEW_APPROVED, State.USER_APPROVED, State.PREFLIGHT_VALIDATED,
    }:
        return State.ENROLLED
    if event == "INTERRUPTED" and state in _SPENT:
        return State.UNKNOWN_COST
    try:
        return _ALLOWED[state, event]
    except KeyError:
        raise TransitionRejected("CANARY_TRANSITION_REJECTED") from None
