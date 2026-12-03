from hashlib import sha256
from time import time

import hmac
import httpx
import pytest

from .model_provider import (LiveProvider, MAX_INPUT, MAX_OUTPUT, ModelFailure, canonical,
                             parse_object, wire)

PLAN={"question":"合成门店流量与支付", "stores":["S1","S2","S3"]}
BOUND_INTENT={"focus":["TRAFFIC_PAYMENT"]}
BOUND_PLAN={"domains":["SHOP","TRADE"]}

def approved(**changes):
    approval={"task":"synthetic-task","run":"synthetic-run","model":"deepseek-flash","purpose":"SYNTHETIC_ONLY",
              "expires":int(time())+45,
              "plan_sha256":sha256(canonical({"validated_intent":BOUND_INTENT,"analysis_plan":BOUND_PLAN})).hexdigest(),
              "request_sha256":[sha256(wire("plan",PLAN)).hexdigest(),
                                                         sha256(wire("findings",{})).hexdigest()]}
    approval.update(changes)
    raw=canonical(approval)
    authority="synthetic-approval-test-fixture-000000"
    return {"MERCHANT_MODEL_LIVE_ENABLED":"1","MERCHANT_MODEL_APPROVAL":raw.decode(),
            "MERCHANT_MODEL_APPROVAL_SECRET":authority,
            "MERCHANT_MODEL_APPROVAL_MAC":hmac.new(authority.encode(),raw,sha256).hexdigest(),
            "MERCHANT_MODEL_KEY":"synthetic-not-a-provider-credential"}

def fake_reply(*,finish="stop",payload='{"fixture":true}',usage=True):
    box={"model":"deepseek-flash","choices":[{"finish_reason":finish,"message":{"content":payload}}],
         "usage":{"prompt_tokens":191,"completion_tokens":13} if usage else None}
    return httpx.Response(200,json=box)


@pytest.mark.parametrize("env", [{},{"MERCHANT_MODEL_LIVE_ENABLED":"1"}])
def test_unauthorized_fails_before_transport(env):
    def forbidden(_):
        pytest.fail("unexpected model request")
    with pytest.raises(ModelFailure,match="MODEL_LIVE_UNAUTHORIZED"):
        LiveProvider("synthetic-task","synthetic-run",env,transport=httpx.MockTransport(forbidden))


@pytest.mark.parametrize("mod", [{"task":"different"},{"purpose":"PRODUCTION"},{"expires":0},{"run":"wrong"}])
def test_approval_is_bound(mod):
    with pytest.raises(ModelFailure,match="MODEL_LIVE_UNAUTHORIZED"):
        LiveProvider("synthetic-task","synthetic-run",approved(**mod),transport=httpx.MockTransport(lambda _:None))


def test_approved_exact_wire_and_request_limits():
    captured=[]
    def record(request):
        captured.append(request)
        return fake_reply()
    provider=LiveProvider("synthetic-task","synthetic-run",approved(),transport=httpx.MockTransport(record))
    with pytest.raises(ModelFailure,match="MODEL_LIVE_UNAUTHORIZED"):
        provider.complete("plan",{"question":"different"})
    assert not captured
    assert provider.complete("plan",PLAN)=={"fixture":True}
    with pytest.raises(ModelFailure,match="MODEL_LIVE_UNAUTHORIZED"):
        provider.complete("findings",{})
    assert len(captured)==1
    provider.bind_plan(BOUND_INTENT,BOUND_PLAN)
    assert provider.complete("findings",{})=={"fixture":True}
    with pytest.raises(ModelFailure,match="MODEL_CALL_LIMIT"):
        provider.complete("findings",{})
    assert len(captured)==2 and provider.usage.requests==2 and provider.usage.input_tokens==382
    assert all(str(r.url)=="https://api.deepseek.com/chat/completions" for r in captured)
    assert all(parse_object(r.content)["max_tokens"]==MAX_OUTPUT for r in captured)
    assert provider.usage.estimated_usd=="0.000146"


@pytest.mark.parametrize("finish,payload,usage,code", [
    ("length","{",True,"MODEL_TRUNCATED"),("stop"," ",True,"MODEL_FORMAT_INVALID"),
    ("stop",'{"a":1,"a":2}',True,"MODEL_FORMAT_INVALID"),("stop","{}",False,"MODEL_USAGE_UNKNOWN"),
    ("tool_calls","{}",True,"MODEL_FORMAT_INVALID"),
])
def test_response_failure_has_unknown_cost_and_no_retry(finish,payload,usage,code):
    called=[]
    def response(request):
        called.append(request)
        return fake_reply(finish=finish,payload=payload,usage=usage)
    provider=LiveProvider("synthetic-task","synthetic-run",approved(),transport=httpx.MockTransport(response))
    with pytest.raises(ModelFailure,match=code):
        provider.complete("plan",PLAN)
    assert len(called)==provider.usage.failures==1
    assert provider.usage.estimated_usd=="UNKNOWN_COST"


def test_plan_mismatch_latches_rejection():
    provider=LiveProvider("synthetic-task","synthetic-run",approved(),transport=httpx.MockTransport(lambda _:fake_reply()))
    provider.complete("plan",PLAN)
    with pytest.raises(ModelFailure,match="MODEL_LIVE_UNAUTHORIZED"):
        provider.bind_plan({"focus":["FEEDBACK"]},BOUND_PLAN)
    with pytest.raises(ModelFailure,match="MODEL_LIVE_UNAUTHORIZED"):
        provider.bind_plan(BOUND_INTENT,BOUND_PLAN)
    with pytest.raises(ModelFailure,match="MODEL_LIVE_UNAUTHORIZED"):
        provider.complete("findings",{})
    assert provider.usage.requests==1


def test_timeout_is_unknown_and_never_retry():
    counts=[]
    def timeout(request):
        counts.append(request)
        raise httpx.ReadTimeout("mock dropped response")
    provider=LiveProvider("synthetic-task","synthetic-run",approved(),transport=httpx.MockTransport(timeout))
    with pytest.raises(ModelFailure,match="MODEL_TIMEOUT_UNKNOWN"):
        provider.complete("plan",PLAN)
    with pytest.raises(ModelFailure,match="MODEL_OUTCOME_UNKNOWN"):
        provider.complete("findings",{})
    assert len(counts)==1


def test_local_input_limit():
    with pytest.raises(ModelFailure,match="MODEL_INPUT_LIMIT"):
        wire("plan",{"text":"x"*MAX_INPUT})
