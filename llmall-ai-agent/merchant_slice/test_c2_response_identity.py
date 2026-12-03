"""C3 compatibility and fail-closed supplier identity over synthetic bytes."""
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import socket

import pytest

from merchant_slice.c2_response_identity import (
    IdentityError, TransportReceipt, decode_supplier_response,
)
from merchant_slice.marketing_replay_provider import _sealed_runtime, fixture_envelope


ARCHIVE = Path(
    "D:/codex/Chat/2026-11-11/referenced-chatgpt-conversation-this-is-an-2/"
    "outputs/AGENT-NEXT-21-WP17-R3-EVIDENCE.zip"
)
NOW = datetime(2026, 11, 28, 9, tzinfo=timezone.utc)
WIRE = b'{"contract":"synthetic-c2-test"}'
MOCK_CREDENTIAL = "wp54-mock-ONLY-credential"
COMPLETION_ID = "c9ea47a2-718f-40d4-9301-c58b10fc9c67"
TARGET = "DeepSeek-V4.1-Flash-1017"


def binding():
    return {
        "authorizationId": "c2-synthetic-test",
        "requestId": "1" * 64,
        "provider": "DeepSeek",
        "model": "deepseek-flash",
        "targetModelVersion": TARGET,
        "wireBodyHash": sha256(WIRE).hexdigest(),
        "maxInputTokens": 8192,
        "maxOutputTokens": 3072,
    }


def envelope(**changes):
    value = fixture_envelope({"schemaVersion": "marketing-strategy-output.v1", "stores": []})
    value.update(id=COMPLETION_ID, model=TARGET)
    value["usage"].update(prompt_tokens=8192, completion_tokens=3072, total_tokens=11264,
                          prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=8192)
    value.update(changes)
    return value


def raw(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def decode(body, *, receipt=None, auth=None):
    auth = auth if auth is not None else binding()
    receipt = receipt if receipt is not None else TransportReceipt.capture(auth, WIRE, body, NOW)
    return decode_supplier_response(
        body, authorization=auth, transport=receipt, archive_path=ARCHIVE,
        credential=MOCK_CREDENTIAL)


def test_positive_binds_private_id_model_request_and_token_caps(monkeypatch):
    def never(*args, **kwargs):
        pytest.fail("The identity verifier attempted network I/O")
    monkeypatch.setattr(socket, "socket", never)
    monkeypatch.setattr(socket, "create_connection", never)
    monkeypatch.setattr(socket, "getaddrinfo", never)
    body = raw(envelope())
    result = decode(body)
    record = result.public_record()
    assert result.completion_id == COMPLETION_ID
    assert result.actual_model == TARGET
    assert result.input_tokens == 8192 and result.output_tokens == 3072
    assert result.provider == "DeepSeek"
    assert record == {
        "schemaVersion": "deepseek-live-response.v1",
        "transportSource": "MOCK_TRANSPORT",
        "authorizationId": "c2-synthetic-test",
        "requestId": "1" * 64,
        "provider": "DeepSeek",
        "wireBodyHash": sha256(WIRE).hexdigest(),
        "responseBodyHash": sha256(body).hexdigest(),
        "supplierCompletionIdSha256": sha256(COMPLETION_ID.encode("ascii")).hexdigest(),
        "actualModel": TARGET,
        "modelIdentity": "TARGET_RELEASE_REPORTED",
        "receivedAt": "2026-11-28T09:00:00Z",
        "finishReason": "stop",
        "usage": {"prompt_tokens": 8192, "completion_tokens": 3072},
    }
    assert COMPLETION_ID not in repr(result) and COMPLETION_ID not in json.dumps(record)
    assert MOCK_CREDENTIAL not in repr(result) and MOCK_CREDENTIAL not in json.dumps(record)
    assert "system_fingerprint" not in record and "stores" not in record


def test_observed_alias_does_not_claim_immutable_version():
    response = decode(raw(envelope(model="deepseek-flash")))
    assert response.actual_model == "deepseek-flash"
    assert response.public_record()["modelIdentity"] == "ALIAS_REPORTED_VERSION_UNATTESTED"


@pytest.mark.parametrize(("change", "code"), [
    ({"id": None}, "C2_SUPPLIER_COMPLETION_ID_INVALID"),
    ({"id": 31}, "C2_SUPPLIER_COMPLETION_ID_INVALID"),
    ({"id": "a" * 1025}, "C2_SUPPLIER_COMPLETION_ID_INVALID"),
    ({"id": "x\n" + COMPLETION_ID}, "C2_SUPPLIER_COMPLETION_ID_INVALID"),
    ({"id": COMPLETION_ID.upper()}, "C2_SUPPLIER_COMPLETION_ID_INVALID"),
    ({"id": "Bearer fixture-mock-sensitive"}, "C2_RESPONSE_SENSITIVE"),
    ({"model": None}, "C2_RESPONSE_MODEL_INVALID"),
    ({"model": "different-model"}, "C2_RESPONSE_MODEL_INVALID"),
    ({"usage": None}, "C2_RESPONSE_USAGE_UNKNOWN"),
    ({"vendor_metadata": MOCK_CREDENTIAL}, "C2_RESPONSE_SENSITIVE"),
])
def test_invalid_supplier_fields_have_only_closed_error_codes(change, code):
    with pytest.raises(IdentityError) as caught:
        decode(raw(envelope(**change)))
    assert str(caught.value) == code
    assert MOCK_CREDENTIAL not in repr(caught.value)


@pytest.mark.parametrize(("field", "code"), [
    ("id", "C2_SUPPLIER_COMPLETION_ID_INVALID"),
    ("model", "C2_RESPONSE_MODEL_INVALID"),
    ("usage", "C2_RESPONSE_USAGE_UNKNOWN"),
])
def test_missing_supplier_fields(field, code):
    value = envelope()
    del value[field]
    with pytest.raises(IdentityError, match=f"^{code}$"):
        decode(raw(value))


def test_legacy_replay_has_no_completion_id_and_still_decodes():
    reply = fixture_envelope({"x": "replay"})
    with _sealed_runtime(str(ARCHIVE)) as modules:
        adapter = modules["deepseek_adapter"].DeepSeekChatCompletionsAdapter(tokenizer=object())
        assert adapter.decode(raw(reply)).rejection.value == "ACCEPTED"
    with pytest.raises(IdentityError, match="^C2_SUPPLIER_COMPLETION_ID_INVALID$"):
        decode(raw(reply))


def test_truncation_refused_even_with_valid_identity():
    value = envelope()
    value["choices"][0]["finish_reason"] = "length"
    with pytest.raises(IdentityError, match="^C2_RESPONSE_FINISH_LENGTH$"):
        decode(raw(value))


@pytest.mark.parametrize("body", [b"not-json", b'{"id":"a","id":"b"}', b'{"number":NaN}'])
def test_strict_parse_rejects_invalid_json_duplicates_and_nonfinite(body):
    with pytest.raises(IdentityError, match="^C2_RESPONSE_JSON_INVALID$"):
        decode(body)


def test_valid_outer_envelope_cannot_hide_malformed_inner_json():
    value = envelope()
    value["choices"][0]["message"]["content"] = '{"duplicate":1,"duplicate":2}'
    with pytest.raises(IdentityError, match="^C2_RESPONSE_OUTPUT_INVALID$"):
        decode(raw(value))


def test_caps_hold_even_after_valid_numeric_usage_decodes():
    reply = envelope()
    reply["usage"].update(prompt_tokens=8193, prompt_cache_miss_tokens=8193, total_tokens=11265)
    with pytest.raises(IdentityError, match="^C2_RESPONSE_TOKEN_LIMIT$"):
        decode(raw(reply))


def test_output_cap_holds_even_after_valid_numeric_usage_decodes():
    reply = envelope()
    reply["usage"].update(completion_tokens=3073, total_tokens=11265)
    with pytest.raises(IdentityError, match="^C2_RESPONSE_TOKEN_LIMIT$"):
        decode(raw(reply))


def test_exact_credential_check_applies_even_to_uuid_shaped_supplier_id():
    body = raw(envelope())
    auth = binding()
    receipt = TransportReceipt.capture(auth, WIRE, body, NOW)
    with pytest.raises(IdentityError, match="^C2_RESPONSE_SENSITIVE$"):
        decode_supplier_response(
            body, authorization=auth, transport=receipt, archive_path=ARCHIVE,
            credential=COMPLETION_ID)


@pytest.mark.parametrize("target", ["authorization_id", "request_id", "wire_body_hash", "response_body_hash"])
def test_receipt_requires_exact_same_request_and_response(target):
    body = raw(envelope())
    original = TransportReceipt.capture(binding(), WIRE, body, NOW)
    with pytest.raises(IdentityError, match="^C2_RESPONSE_BINDING_MISMATCH$"):
        decode(body, receipt=replace(original, **{target: "f" * 64}))


def test_wrong_wire_cannot_produce_a_transport_receipt():
    with pytest.raises(IdentityError, match="^C2_RESPONSE_BINDING_MISMATCH$"):
        TransportReceipt.capture(binding(), b"wrong", raw(envelope()), NOW)


def test_actual_transport_mode_is_unavailable_for_c3():
    body = raw(envelope())
    receipt = TransportReceipt.capture(binding(), WIRE, body, NOW)
    with pytest.raises(IdentityError, match="^C2_RESPONSE_ORIGIN_FORBIDDEN$"):
        decode(body, receipt=replace(receipt, source="LIVE_TRANSPORT"))


def test_storage_raw_recheck_detects_typed_identity_substitution():
    original = raw(envelope())
    response = decode(original)
    response.assert_matches_response_bytes(original)
    with pytest.raises(IdentityError, match="^C2_RESPONSE_BINDING_MISMATCH$"):
        replace(response, actual_model="deepseek-flash").assert_matches_response_bytes(original)
    with pytest.raises(IdentityError, match="^C2_RESPONSE_BINDING_MISMATCH$"):
        replace(response, completion_id="2bfadba3-fa32-4cdf-9043-a923c356408b").assert_matches_response_bytes(original)


def test_digest_verification_accepts_only_identical_response_bytes():
    original = raw(envelope())
    response = decode(original)
    with pytest.raises(IdentityError, match="^C2_RESPONSE_BINDING_MISMATCH$"):
        response.assert_matches_response_bytes(original + b" ")
