"""Offline lifecycle and actual runner refusal regression."""
import pytest

from deployment_lifecycle import State, TransitionRejected, transition
import run_live_canary as runner


FIXTURE = (
    "ENROLL_FIXTURE", "REVIEW_MATCHED", "USER_HMAC_VERIFIED",
    "PREFLIGHT_VALIDATED", "DURABLE_CLAIM_FIXTURE", "SIMULATE_REQUEST_01",
    "SIMULATE_VERIFIED_REQUEST_02", "RECONCILE_FIXTURE",
)


def walk(length):
    state = State.UNENROLLED
    for event in FIXTURE[:length]:
        state = transition(state, event)
    return state


def test_only_complete_synthetic_trace_reconciles():
    assert walk(len(FIXTURE)) == State.RESULT_RECONCILIATION


@pytest.mark.parametrize("state", list(State))
def test_dry_run_cannot_consume_or_reset(state):
    assert transition(state, "DRY_RUN") == state


@pytest.mark.parametrize("fault", ["APPROVAL_INVALID", "APPROVAL_EXPIRED"])
def test_authorization_failures_leave_claim_unused(fault):
    state = transition(walk(4), fault)
    assert state == State.ENROLLED
    with pytest.raises(TransitionRejected):
        transition(state, "DURABLE_CLAIM_FIXTURE")


@pytest.mark.parametrize("length", [5, 6, 7])
def test_claim_or_inflight_uncertainty_is_one_way(length):
    state = transition(walk(length), "INTERRUPTED")
    assert state == State.UNKNOWN_COST
    for event in (*FIXTURE, "RETRY", "RESET", "SEND_LIVE"):
        with pytest.raises(TransitionRejected):
            transition(state, event)


def test_live_gate_refuses_before_state_and_transport(monkeypatch):
    def forbidden(*_, **__):
        pytest.fail("LIVE hard gate must precede approval and transport")
    monkeypatch.setattr(runner, "approval_preflight", forbidden)
    monkeypatch.setattr(runner, "tracked_provider", forbidden)
    with pytest.raises(runner.Refusal, match="^LIVE_TRUST_REVIEW_PENDING$"):
        runner.live_run(None, None)
