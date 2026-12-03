"""C2 R2 provider admission and egress design invariants, with LIVE still closed."""
from dataclasses import dataclass, fields

from .c2_response_identity import MODEL_ALIAS, PROVIDER

C2_MOCK = "C2_MOCK"
C2_PRODUCTION_BLOCKED = "C2_PRODUCTION_BLOCKED"
C2_PRODUCTION_READY = "C2_PRODUCTION_READY"

TRUST_BLOCKER = "C2_TRUST_ANCHOR_NOT_ESTABLISHED"
CREDENTIAL_BLOCKER = "C2_CREDENTIAL_SOURCE_NOT_VERIFIED"
EGRESS_BLOCKER = "C2_PRODUCTION_EGRESS_NOT_ESTABLISHED"


class GateDenied(ValueError):
    """Fixed status codes safe to expose without including configuration."""


def provider_mode(mode):
    """Guard the entry point before it can load trust, claim credentials or send."""
    if type(mode) is not str:
        raise GateDenied("C2_PROVIDER_MODE_INVALID")
    if mode == C2_MOCK:
        return C2_MOCK
    if mode == C2_PRODUCTION_BLOCKED:
        raise GateDenied(C2_PRODUCTION_BLOCKED)
    if mode == C2_PRODUCTION_READY:
        raise GateDenied("C2_PRODUCTION_READY_NOT_ESTABLISHED")
    raise GateDenied("C2_PROVIDER_MODE_INVALID")


@dataclass(frozen=True, slots=True)
class EgressPolicy:
    """The draft outlet contract. Validation grants no network capability."""

    hostname: str = "api.deepseek.com"
    scheme: str = "https"
    port: int = 443
    method: str = "POST"
    path: str = "/chat/completions"
    provider: str = PROVIDER
    model: str = MODEL_ALIAS
    allow_direct: bool = False
    allow_generic_proxy: bool = False
    tls_verify: bool = True
    permit_redirects: bool = False
    permit_retries: bool = False
    outbound_audit: bool = True
    isolate_worker: bool = True
    service_identity_required: bool = True
    secret_logging_allowed: bool = False

    @property
    def endpoint(self):
        return f"{self.scheme}://{self.hostname}{self.path}"


EGRESS_POLICY = EgressPolicy()


def validate_egress_policy(policy):
    if (type(policy) is not EgressPolicy
            or any(type(getattr(policy, f.name)) is not type(getattr(EGRESS_POLICY, f.name))
                   for f in fields(EgressPolicy))
            or policy != EGRESS_POLICY):
        raise GateDenied("C2_EGRESS_POLICY_REJECTED")
    return policy


def authorize_egress_target(method, endpoint):
    """Validate the exact endpoint metadata for review only. Does not resolve it."""
    policy = validate_egress_policy(EGRESS_POLICY)
    if type(method) is not str or method != policy.method or type(endpoint) is not str or endpoint != policy.endpoint:
        raise GateDenied("C2_EGRESS_TARGET_REJECTED")
