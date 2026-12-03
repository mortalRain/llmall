"""Scheme A contract tests. Approval records, keys and signatures are synthetic fixtures."""
from copy import deepcopy
from types import SimpleNamespace
from hashlib import sha256
import hmac
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import secrets
import sys
import time

import pytest


_spec=spec_from_file_location("next40_scheme_a_runner",Path(__file__).with_name("run_live_canary.py"))
assert _spec is not None and _spec.loader is not None
runner=module_from_spec(_spec)
sys.modules[_spec.name]=runner
_spec.loader.exec_module(runner)

# This head is intentionally incompatible with the reviewed candidate.
TEST_HEAD="1"*40
MANIFEST_SHA="9"*64
IDENTITY=SimpleNamespace(head=TEST_HEAD,manifest_sha256=MANIFEST_SHA)


@pytest.fixture
def candidate(monkeypatch):
    frozen=runner.load_frozen(runner.ROOT)
    key=bytearray(secrets.token_bytes(32))
    policy={
        "provider":"DeepSeek","modelAlias":"deepseek-flash","modelVersion":"DeepSeek-V4.1-Flash-1017",
        "endpoint":runner.ENDPOINT,"taskId":runner.TASK_ID,"runId":runner.RUN_ID,"candidateHead":TEST_HEAD,
        "requestSha256":list(frozen.digests),"planSha256":runner.PLAN_SHA,
        "syntheticDataSha256":runner.FROZEN_HASHES[runner.FIXTURE],
        "limits":runner.LIMITS.copy(),"purpose":"SYNTHETIC_ONLY",
        "replayScope":"ONE_HOST_ONE_PRINCIPAL_WITH_INTACT_STATE",
    }
    policy_raw=runner.canonical(policy)
    policy_digest=sha256(policy_raw).hexdigest()
    scope={
        "taskId":runner.TASK_ID,"runId":runner.RUN_ID,"candidateHead":TEST_HEAD,
        "requestSha256":list(frozen.digests),"planSha256":runner.PLAN_SHA,
        "syntheticDataSha256":runner.FROZEN_HASHES[runner.FIXTURE],"provider":"DeepSeek",
        "modelAlias":"deepseek-flash","modelVersion":"DeepSeek-V4.1-Flash-1017","endpoint":runner.ENDPOINT,
        "policySha256":policy_digest,"candidateManifestSha256":MANIFEST_SHA,
        "purpose":"SYNTHETIC_ONLY","limits":runner.LIMITS.copy(),
        "replayScope":"ONE_HOST_ONE_PRINCIPAL_WITH_INTACT_STATE",
    }
    record={
        "decision":"APPROVE_TECHNICAL_SCOPE","taskId":runner.TASK_ID,"runId":runner.RUN_ID,
        "scopeSha256":sha256(runner.canonical(scope)).hexdigest(),"candidateHead":TEST_HEAD,
        "requestSha256":list(frozen.digests),"policySha256":policy_digest,
        "approvalType":"CONVERSATION_AUDIT_RECORD","cryptographicSignature":False,
    }
    record_raw=runner.canonical(record)
    receipt={**scope,"role":"USER_APPROVAL","decision":"AUTHORIZE_CANARY",
             "chatgptReviewSha256":sha256(record_raw).hexdigest(),"expires":int(time.time())+60}
    monkeypatch.setattr(runner,"read_provider_policy",lambda:policy_raw,raising=False)
    monkeypatch.setattr(runner,"load_authority_pins",lambda:{"USER":sha256(key).hexdigest()})
    return frozen,key,policy,record,receipt


def apply(candidate, *, overrides=None, review_overrides=None, bad_mac=False):
    frozen,key,_,record,receipt=candidate
    raw=runner.canonical({**receipt,**(overrides or {})})
    review=runner.canonical({**record,**(review_overrides or {})})
    mac=hmac.new(key,raw,sha256).hexdigest() if not bad_mac else "0"*64
    expires, _ = runner._approval_scope(frozen, IDENTITY, review, raw, runner.read_provider_policy)
    runner._verify_user(raw, mac, key, runner.load_authority_pins)
    return expires


def test_verified_hmac_binds_audited_record_and_policy_without_chatgpt_keys(candidate):
    assert apply(candidate)==candidate[4]["expires"]


def test_missing_conversation_record_rejects_before_policy_access(candidate, monkeypatch):
    monkeypatch.setattr(runner,"read_provider_policy",lambda:pytest.fail("missing audit record must stop first"))
    with pytest.raises(runner.Refusal,match="CHATGPT_REVIEW_REQUIRED"):
        runner._approval_scope(candidate[0], IDENTITY, None, b"", runner.read_provider_policy)


@pytest.mark.parametrize("changes",[
    {"candidateHead":"2"*40},{"syntheticDataSha256":"a"*64},
    {"endpoint":"https://example.invalid/"},{"purpose":"LIVE"},
    {"scope":"invented"},{"policySha256":"a"*64},{"chatgptReviewSha256":"a"*64},
])
def test_valid_signature_for_changed_scope_refuses(candidate,changes):
    with pytest.raises(runner.Refusal,match="USER_APPROVAL_SCOPE_MISMATCH"):
        apply(candidate,overrides=changes)


def test_request_order_is_part_of_signed_scope(candidate):
    with pytest.raises(runner.Refusal,match="USER_APPROVAL_SCOPE_MISMATCH"):
        apply(candidate,overrides={"requestSha256":list(reversed(candidate[0].digests))})


def test_policy_digest_change_refuses(candidate,monkeypatch):
    modified=deepcopy(candidate[2])
    modified["limits"]["inputTokens"]=12001
    monkeypatch.setattr(runner,"read_provider_policy",lambda:runner.canonical(modified))
    with pytest.raises(runner.Refusal,match="PROVIDER_POLICY_INVALID"):
        apply(candidate)


@pytest.mark.parametrize("changes",[{"scopeSha256":"f"*64},{"cryptographicSignature":True},{"cryptographicSignature":0}])
def test_changed_conversation_record_denies(candidate,changes):
    with pytest.raises(runner.Refusal,match="CHATGPT_REVIEW_INVALID"):
        apply(candidate,review_overrides=changes)


def test_user_mac_mismatch(candidate):
    with pytest.raises(runner.Refusal,match="USER_APPROVAL_INVALID"):
        apply(candidate,bad_mac=True)


def test_user_receipt_expired(candidate):
    with pytest.raises(runner.Refusal,match="USER_APPROVAL_EXPIRED"):
        apply(candidate,overrides={"expires":int(time.time())-1})


def test_noncanonical_duplicate_field_even_with_correct_mac_denies(candidate):
    frozen,key,_,record,receipt=candidate
    raw=b'{"role":"USER_APPROVAL",'+runner.canonical(receipt)[1:]
    mac=hmac.new(key,raw,sha256).hexdigest()
    with pytest.raises(runner.Refusal,match="USER_APPROVAL_INVALID"):
        runner._approval_scope(frozen, IDENTITY, runner.canonical(record), raw, runner.read_provider_policy)


def test_wrong_user_authority_pin_refuses(candidate,monkeypatch):
    monkeypatch.setattr(runner,"load_authority_pins",lambda:{"USER":"f"*64})
    with pytest.raises(runner.Refusal,match="USER_AUTHORITY_UNTRUSTED"):
        apply(candidate)
