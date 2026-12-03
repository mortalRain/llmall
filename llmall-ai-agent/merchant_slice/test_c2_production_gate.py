"""R2 provider-mode policy tests. All values and endpoints are local metadata."""
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from merchant_slice.c2_production_gate import (
    C2_MOCK, C2_PRODUCTION_BLOCKED, C2_PRODUCTION_READY, EGRESS_POLICY, GateDenied,
    authorize_egress_target, provider_mode, validate_egress_policy,
)


def test_mock_enters_the_existing_worker_flow(monkeypatch):
    from merchant_slice.c2_linux_worker import DockerC2Worker

    class ExistingWorkerEntered(RuntimeError):
        pass

    def entered(self, now):
        raise ExistingWorkerEntered

    monkeypatch.setattr(DockerC2Worker, "open_session", entered)
    assert provider_mode(C2_MOCK) == C2_MOCK
    for options in ({}, {"mode": C2_MOCK}):
        with pytest.raises(ExistingWorkerEntered):
            DockerC2Worker(Path("unused")).execute(None, None, None, **options)


@pytest.mark.parametrize(("mode", "code"), [
    (None, "C2_PROVIDER_MODE_INVALID"), ("LIVE_AB_ONESHOT", "C2_PROVIDER_MODE_INVALID"),
    ("C2_SINGLE_CALL_V1", "C2_PROVIDER_MODE_INVALID"), ("mock", "C2_PROVIDER_MODE_INVALID"),
    (C2_PRODUCTION_BLOCKED, "C2_PRODUCTION_BLOCKED"),
    (C2_PRODUCTION_READY, "C2_PRODUCTION_READY_NOT_ESTABLISHED"),
])
def test_production_or_unknown_mode_cannot_fall_back_or_open_resources(mode, code, monkeypatch):
    from merchant_slice.c2_linux_worker import DockerC2Worker

    def forbidden(*args):
        pytest.fail("Mock, credential or transport code must not run")

    monkeypatch.setattr(DockerC2Worker, "open_session", forbidden)
    with pytest.raises(GateDenied, match=f"^{code}$"):
        DockerC2Worker(Path("unused")).execute(None, None, None, mode=mode)


@pytest.mark.parametrize(("field", "value"), [
    ("allow_direct", True), ("allow_direct", 0), ("allow_generic_proxy", True), ("tls_verify", False),
    ("hostname", "example.invalid"), ("path", "/other"), ("port", 80),
    ("permit_redirects", True), ("permit_retries", True), ("outbound_audit", False),
    ("isolate_worker", False), ("service_identity_required", False),
    ("secret_logging_allowed", True), ("scheme", "http"),
])
def test_an_egress_control_cannot_be_weakened(field, value):
    with pytest.raises(GateDenied, match="^C2_EGRESS_POLICY_REJECTED$"):
        validate_egress_policy(replace(EGRESS_POLICY, **{field: value}))


@pytest.mark.parametrize(("method", "target"), [
    ("GET", "https://api.deepseek.com/chat/completions"),
    ("POST", "https://api.deepseek.com:443/chat/completions"),
    ("POST", "https://api.deepseek.com.evil.invalid/chat/completions"),
    ("POST", "https://api.deepseek.com@evil.invalid/chat/completions"),
    ("POST", "https://api.deepseek.com/chat/completions?x=1"),
    ("POST", "https://api.deepseek.com/chat/completions#x"),
    ("POST", "https://api.deepseek.com/chat/%63ompletions"),
    ("POST", "https://api.deepseek.com./chat/completions"),
])
def test_noncanonical_target_is_rejected(method, target):
    with pytest.raises(GateDenied, match="^C2_EGRESS_TARGET_REJECTED$"):
        authorize_egress_target(method, target)


def test_exact_target_is_design_valid_but_no_production_readiness():
    assert validate_egress_policy(EGRESS_POLICY) is EGRESS_POLICY
    assert authorize_egress_target("POST", "https://api.deepseek.com/chat/completions") is None
    with pytest.raises(GateDenied, match="^C2_EGRESS_POLICY_REJECTED$"):
        validate_egress_policy(asdict(EGRESS_POLICY))
    with pytest.raises(GateDenied, match="^C2_PRODUCTION_READY_NOT_ESTABLISHED$"):
        provider_mode(C2_PRODUCTION_READY)
