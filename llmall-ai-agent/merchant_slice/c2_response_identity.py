"""C2 supplier identity over a bounded response from the reviewed mock boundary.

This extension does not replace the frozen parser or create a sending capability.
The caller verifies the signed authorization before capturing a transport receipt.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
import re
from uuid import UUID

if __package__:
    from .marketing_replay_provider import MAX_RESPONSE_BYTES, _sealed_runtime
    from .model_provider import ModelFailure, parse_object
else:
    from marketing_replay_provider import MAX_RESPONSE_BYTES, _sealed_runtime
    from model_provider import ModelFailure, parse_object


PROVIDER = "DeepSeek"
MODEL_ALIAS = "deepseek-flash"
TARGET_MODEL = "DeepSeek-V4.1-Flash-1017"
RESPONSE_VERSION = "deepseek-live-response.v1"
MOCK_SOURCE = "MOCK_TRANSPORT"
HASH = re.compile(r"[0-9a-f]{64}")
PILOT_ID = re.compile(r"[A-Za-z0-9_-]{1,96}")


class IdentityError(ValueError):
    """Only constant diagnostics may cross the response failure boundary."""


def _bound_context(authorization):
    if type(authorization) is not dict:
        raise IdentityError("C2_RESPONSE_BINDING_MISMATCH")
    auth_id = authorization.get("authorizationId")
    request_id = authorization.get("requestId")
    wire_hash = authorization.get("wireBodyHash")
    if (type(auth_id) is not str or not PILOT_ID.fullmatch(auth_id)
            or type(request_id) is not str or not HASH.fullmatch(request_id)
            or type(wire_hash) is not str or not HASH.fullmatch(wire_hash)
            or authorization.get("provider") != PROVIDER
            or authorization.get("model") != MODEL_ALIAS
            or authorization.get("targetModelVersion") != TARGET_MODEL
            or type(authorization.get("maxInputTokens")) is not int
            or authorization["maxInputTokens"] != 8192
            or type(authorization.get("maxOutputTokens")) is not int
            or authorization["maxOutputTokens"] != 3072):
        raise IdentityError("C2_RESPONSE_BINDING_MISMATCH")
    return auth_id, request_id, wire_hash


def _check_size(raw):
    if type(raw) is not bytes or not (0 < len(raw) <= MAX_RESPONSE_BYTES):
        raise IdentityError("C2_RESPONSE_SIZE")


def _received_at(value):
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise IdentityError("C2_RESPONSE_CLOCK_INVALID")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class TransportReceipt:
    """Run-private receipt produced from the exact bytes exchanged by the mock."""

    authorization_id: str
    request_id: str
    wire_body_hash: str
    response_body_hash: str = field(repr=False)
    received_at: datetime
    source: str = MOCK_SOURCE

    @classmethod
    def capture(cls, binding, wire, raw, received_at):
        auth_id, request_id, wire_hash = _bound_context(binding)
        if type(wire) is not bytes or not compare_digest(sha256(wire).hexdigest(), wire_hash):
            raise IdentityError("C2_RESPONSE_BINDING_MISMATCH")
        _check_size(raw)
        _received_at(received_at)
        return cls(auth_id, request_id, wire_hash, sha256(raw).hexdigest(), received_at)


@dataclass(frozen=True, slots=True)
class SupplierResponse:
    """Validated bounded fields, fresh from one sealed adapter decode.

    The raw ID and inner message are private. The C2 sidecar records the private ID
    with a uniqueness constraint. Every public export uses public_record().
    """

    authorization_id: str
    request_id: str
    wire_body_hash: str
    response_body_hash: str
    received_at: str
    completion_id: str = field(repr=False)
    actual_model: str
    input_tokens: int
    output_tokens: int
    finish_reason: str
    output: bytes = field(repr=False)
    provider: str = PROVIDER
    source: str = MOCK_SOURCE

    def __post_init__(self):
        _completion_id(self.completion_id)
        if (type(self.authorization_id) is not str or not PILOT_ID.fullmatch(self.authorization_id)
                or any(type(value) is not str or not HASH.fullmatch(value) for value in
                       (self.request_id, self.wire_body_hash, self.response_body_hash))
                or self.provider != PROVIDER or self.source != MOCK_SOURCE
                or self.actual_model not in (MODEL_ALIAS, TARGET_MODEL)
                or self.finish_reason != "stop" or type(self.output) is not bytes
                or type(self.input_tokens) is not int or not 0 < self.input_tokens <= 8192
                or type(self.output_tokens) is not int or not 0 < self.output_tokens <= 3072):
            raise IdentityError("C2_RESPONSE_IDENTITY_FIELDS")
        try:
            normalized_time = _received_at(datetime.fromisoformat(self.received_at))
        except (TypeError, ValueError, OverflowError):
            raise IdentityError("C2_RESPONSE_CLOCK_INVALID") from None
        if normalized_time != self.received_at:
            raise IdentityError("C2_RESPONSE_CLOCK_INVALID")

    @property
    def completion_id_hash(self):
        return sha256(self.completion_id.encode("ascii")).hexdigest()

    def public_record(self):
        return {
            "schemaVersion": RESPONSE_VERSION,
            "transportSource": self.source,
            "authorizationId": self.authorization_id,
            "requestId": self.request_id,
            "provider": self.provider,
            "wireBodyHash": self.wire_body_hash,
            "responseBodyHash": self.response_body_hash,
            "supplierCompletionIdSha256": self.completion_id_hash,
            "actualModel": self.actual_model,
            "modelIdentity": ("TARGET_RELEASE_REPORTED" if self.actual_model == TARGET_MODEL
                              else "ALIAS_REPORTED_VERSION_UNATTESTED"),
            "receivedAt": self.received_at,
            "finishReason": self.finish_reason,
            "usage": {"prompt_tokens": self.input_tokens, "completion_tokens": self.output_tokens},
        }

    def assert_matches_response_bytes(self, raw):
        """Recheck the typed identity against the exact bytes supplied to the ledger."""
        _check_size(raw)
        if not compare_digest(self.response_body_hash, sha256(raw).hexdigest()):
            raise IdentityError("C2_RESPONSE_BINDING_MISMATCH")
        try:
            envelope = parse_object(raw)
            choice, = envelope["choices"]
            usage = envelope["usage"]
            fields = (envelope["id"], envelope["model"], choice["finish_reason"],
                      usage["prompt_tokens"], usage["completion_tokens"],
                      choice["message"]["content"].encode("utf-8"))
        except (ModelFailure, ValueError, KeyError, TypeError, AttributeError):
            raise IdentityError("C2_RESPONSE_BINDING_MISMATCH") from None
        if (type(fields[3]) is not int or type(fields[4]) is not int
                or fields != (self.completion_id, self.actual_model, self.finish_reason,
                              self.input_tokens, self.output_tokens, self.output)):
            raise IdentityError("C2_RESPONSE_BINDING_MISMATCH")


def _completion_id(value):
    # Approve only the bounded canonical UUID form. New vendor formats need review.
    if type(value) is str and len(value) == 36:
        try:
            parsed = UUID(value)
            if str(parsed) == value and parsed.int:
                return value
        except ValueError:
            pass
    raise IdentityError("C2_SUPPLIER_COMPLETION_ID_INVALID")


def decode_supplier_response(raw, *, authorization, transport, archive_path, credential):
    """Validate and bind one reply. No raw provider metadata or credential is returned."""
    auth_id, request_id, wire_hash = _bound_context(authorization)
    if type(transport) is not TransportReceipt or transport.source != MOCK_SOURCE:
        raise IdentityError("C2_RESPONSE_ORIGIN_FORBIDDEN")
    if ((transport.authorization_id, transport.request_id, transport.wire_body_hash)
            != (auth_id, request_id, wire_hash)
            or type(transport.response_body_hash) is not str
            or not HASH.fullmatch(transport.response_body_hash)):
        raise IdentityError("C2_RESPONSE_BINDING_MISMATCH")
    if type(credential) is not str or not credential:
        raise IdentityError("C2_RESPONSE_SECURITY_CONTEXT_REQUIRED")
    received_at = _received_at(transport.received_at)
    _check_size(raw)
    try:
        envelope = parse_object(raw)
    except ModelFailure:
        raise IdentityError("C2_RESPONSE_JSON_INVALID") from None

    with _sealed_runtime(str(archive_path)) as modules:
        scan = modules["failure_evidence"].inspect_structure
        if scan(envelope, credential)["sensitive"]:
            raise IdentityError("C2_RESPONSE_SENSITIVE")
        digest = sha256(raw).hexdigest()
        if not compare_digest(digest, transport.response_body_hash):
            raise IdentityError("C2_RESPONSE_BINDING_MISMATCH")

        completion_id = _completion_id(envelope.get("id"))
        actual_model = envelope.get("model")
        if type(actual_model) is not str or actual_model not in (MODEL_ALIAS, TARGET_MODEL):
            raise IdentityError("C2_RESPONSE_MODEL_INVALID")

        adapter = modules["deepseek_adapter"].DeepSeekChatCompletionsAdapter(tokenizer=object())
        checked = adapter.decode(raw)
        rejection = checked.rejection.value
        if rejection != "ACCEPTED":
            reason = {"USAGE_UNKNOWN": "C2_RESPONSE_USAGE_UNKNOWN",
                      "FINISH_length": "C2_RESPONSE_FINISH_LENGTH"}.get(rejection, "C2_RESPONSE_REJECTED")
            raise IdentityError(reason)
        if (not checked.identityVerified or checked.finish is None or checked.finish.value != "stop"
                or checked.usage is None or type(checked.output) is not bytes):
            raise IdentityError("C2_RESPONSE_REJECTED")
        input_tokens = checked.usage.prompt_tokens
        output_tokens = checked.usage.completion_tokens
        if not 0 < input_tokens <= 8192 or not 0 < output_tokens <= 3072:
            raise IdentityError("C2_RESPONSE_TOKEN_LIMIT")

        try:
            inner = parse_object(checked.output)
        except ModelFailure:
            raise IdentityError("C2_RESPONSE_OUTPUT_INVALID") from None
        if scan(inner, credential)["sensitive"]:
            raise IdentityError("C2_RESPONSE_SENSITIVE")

    return SupplierResponse(auth_id, request_id, wire_hash, digest, received_at,
                            completion_id, actual_model, input_tokens, output_tokens,
                            checked.finish.value, checked.output)
