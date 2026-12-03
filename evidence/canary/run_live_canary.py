"""Standalone NEXT40 synthetic canary. DRY_RUN is the default and blocks sockets."""
import argparse
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import hmac
from importlib.util import module_from_spec, spec_from_file_location
from types import ModuleType
import json
import os
from pathlib import Path
import re
import sys
import time
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
TASK_ID = "fd4dc2f3-aac4-56fc-9b9e-42d3243cd559"
RUN_ID = "779fd266-1b53-50f7-8c0c-f22f866cf6e5"
PLAN_SHA = "4b69f9e7247e4228816e8c45673ce37f782f7fd979f4a4a6b177e5ea1c3d08a2"
MODEL = "deepseek-flash"
VERSION = "DeepSeek-V4.1-Flash-1017"
ENDPOINT = "https://api.deepseek.com/chat/completions"
LOCAL = "http://127.0.0.1:17340"
WAITING = "WAITING_FOR_EXPLICIT_LIVE_MODEL_APPROVAL"
MANIFEST = "decisions/LIVE-REQUEST-HASHES.json"
REQUESTS = ("evidence/canary/REQUEST-01-PLAN.json","evidence/canary/REQUEST-02-FINDINGS.json")
FIXTURE = "evidence/canary/SYNTHETIC-STORES.json"
FROZEN_HASHES = {
    MANIFEST:"4ae361ed48cfc4b3bc1cd757505ec1474733f1d528584dd9d0778e890e5cd83c",
    REQUESTS[0]:"65785566f64518308ee6eea8ac661c6ef5d0c4dfd9d09bdda88debb5ca2c4436",
    REQUESTS[1]:"f4b034f91dce6dd45727541db6136a7608ab279c919a1f3e99c597890756b792",
    FIXTURE:"29b33a2edc7daf555cfecc8b81cdddadd1e5f587294115044d65d7e72c3b649b",
}
RUNTIME_HASHES = {
    "__init__.py":"f9909032bdda57f4c82924ee95f2a5bd86174e47939e66aebe9125713dd2ec5e",
    "model_provider.py":"a402aca39ea26f9b5f4fd2e6c4163c0e9a9f7380cd1001a36e2af513bc21e051",
    "reasoning.py":"35b1c2669ca4e508fe155108670cc6787eea6b8ea8557d63a2a4b59c5ef09ffc",
    "worker.py":"0abdf9c5bf218a027eda2ee1007ef4049f21d6cfab4c5b89d0c72304294b08ff",
    "question_scope.py":"9bc27c7e24dcf48ca789868a1df68eeaf6f73259878b414894d334c4c2c60bfb",
}
LIMITS = {"requests":2,"inputTokens":12000,"outputTokens":1200,"requestUsd":"0.32","taskUsd":"0.64",
          "totalSeconds":5,"transportSeconds":2.5,"automaticRetries":0}
PROVIDER_APPROVAL = "MERCHANT_MODEL_APPROVAL"
KEY = "MERCHANT_MODEL_KEY"


class Refusal(Exception):
    """The message is a fixed, safe outcome code."""


@dataclass(frozen=True)
class Frozen:
    manifest: dict
    fixture: dict
    bodies: tuple[bytes, ...]
    digests: tuple[str, ...]


def sha(raw):
    return sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()


def strict_object(raw):
    def unique(pairs):
        obj={}
        for key,value in pairs:
            if key in obj:
                raise ValueError("duplicate field")
            obj[key]=value
        return obj

    def invalid_constant(_):
        raise ValueError("invalid number")

    decoded=json.loads(raw,object_pairs_hook=unique,parse_constant=invalid_constant)
    if not isinstance(decoded,dict):
        raise ValueError("expected an object")
    return decoded


def pinned_bytes(root, table, code):
    records={}
    for relative,expected in table.items():
        try:
            with (root/relative).open("rb") as stream:
                blob=stream.read(131_073)
        except OSError:
            raise Refusal(code) from None
        if len(blob)>131_072 or sha(blob)!=expected:
            raise Refusal(code)
        records[relative]=blob
    return records


def load_frozen(root):
    sealed=pinned_bytes(root,FROZEN_HASHES,"FROZEN_HASH_MISMATCH")
    manifest=strict_object(sealed[MANIFEST])
    fixture=strict_object(sealed[FIXTURE])
    digests=tuple(FROZEN_HASHES[path] for path in REQUESTS)
    if (manifest["taskId"]!=TASK_ID or manifest["runId"]!=RUN_ID
        or manifest["expectedPlanSha256"]!=PLAN_SHA or manifest["status"]!=WAITING
        or manifest["providerEndpoint"]!=ENDPOINT or manifest["model"]["apiAlias"]!=MODEL
        or manifest["model"]["documentedVersion"]!=VERSION or manifest["storeAliases"]!=fixture["storeAliases"]
        or sha(canonical({"validated_intent":manifest["expectedIntent"],
                          "analysis_plan":manifest["expectedAnalysisPlan"]}))!=PLAN_SHA
        or [item["file"] for item in manifest["requests"]]!=list(REQUESTS)
        or tuple(item["sha256"] for item in manifest["requests"])!=digests
        or manifest["syntheticData"]!={"file":FIXTURE,"sha256":FROZEN_HASHES[FIXTURE]}):
        raise Refusal("FROZEN_SCOPE_MISMATCH")
    return Frozen(manifest,fixture,tuple(sealed[name] for name in REQUESTS),digests)


REPLAY_SCOPE = "ONE_HOST_ONE_PRINCIPAL_WITH_INTACT_STATE"
INSTALL_DIR = Path(r"C:\Program Files\llmall-canary\runtime")
BOOTSTRAP_HASHES = {
    "windows_boundary": "fa8527cbe24389cc5c61fd6c91e34965569371d277eea6ff0fbb62a948d3a8bc",
    "runtime_identity": "961befb1cc590abb33c761b8ce8a5370736f793c2c6a8655e97c3b010a764593",
}


def sibling(name):
    """Load only an adjacent package module, even under Python isolated mode."""
    filename=Path(__file__).resolve().with_name(name+".py")
    if name=="replay_boundary":
        sibling("windows_boundary")
    key=name
    module=sys.modules.get(key)
    if module is not None and getattr(module,"__file__",None)!=str(filename):
        raise Refusal("CANARY_BOUNDARY_UNAVAILABLE")
    if module is None:
        spec=spec_from_file_location(key,filename)
        if spec is None or spec.loader is None:
            raise Refusal("CANARY_BOUNDARY_UNAVAILABLE")
        module=module_from_spec(spec)
        sys.modules[key]=module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules[key]
            raise
    return module


def windows_trust_root():
    boundary=sibling("windows_boundary")
    try:
        return boundary.windows_trust_root()
    except boundary.BoundaryError:
        raise Refusal("APPROVAL_TRUST_UNAVAILABLE") from None


def load_authority_pins():
    boundary=sibling("windows_boundary")
    try:
        return boundary.load_authority_pins()
    except boundary.BoundaryError:
        raise Refusal("APPROVAL_TRUST_UNAVAILABLE") from None


def read_provider_policy():
    boundary=sibling("windows_boundary")
    try:
        return boundary.read_provider_policy()
    except boundary.BoundaryError:
        raise Refusal("PROVIDER_POLICY_UNAVAILABLE") from None


def provider_policy_fields(frozen,candidate_head):
    if not isinstance(candidate_head,str) or not re.fullmatch(r"[0-9a-f]{40}",candidate_head):
        raise Refusal("CANDIDATE_HEAD_INVALID")
    return {
        "provider":"DeepSeek","modelAlias":MODEL,"modelVersion":VERSION,
        "endpoint":ENDPOINT,"taskId":TASK_ID,"runId":RUN_ID,"candidateHead":candidate_head,
        "requestSha256":list(frozen.digests),"planSha256":PLAN_SHA,
        "syntheticDataSha256":FROZEN_HASHES[FIXTURE],"limits":dict(LIMITS),
        "purpose":"SYNTHETIC_ONLY","replayScope":REPLAY_SCOPE,
    }


def canonical_record(raw,error):
    if type(raw) is not bytes or not 0<len(raw)<=8192:
        raise Refusal(error)
    try:
        record=strict_object(raw)
        if canonical(record)!=raw:
            raise Refusal(error)
    except (ValueError,RecursionError):
        raise Refusal(error) from None
    return record


def _approval_scope(frozen, identity, review_record, user_approval, read_policy):
    candidate_head = identity.head
    if review_record is None:
        raise Refusal("CHATGPT_REVIEW_REQUIRED")
    review=canonical_record(review_record,"CHATGPT_REVIEW_INVALID")
    expected_policy=provider_policy_fields(frozen,candidate_head)
    policy=read_policy()
    if policy!=canonical(expected_policy):
        raise Refusal("PROVIDER_POLICY_INVALID")
    policy_digest=sha(policy)
    scope={**expected_policy,"policySha256":policy_digest,
           "candidateManifestSha256":identity.manifest_sha256}
    expected_review={
        "decision":"APPROVE_TECHNICAL_SCOPE","taskId":TASK_ID,"runId":RUN_ID,
        "scopeSha256":sha(canonical(scope)),"candidateHead":candidate_head,
        "requestSha256":list(frozen.digests),"policySha256":policy_digest,
        "approvalType":"CONVERSATION_AUDIT_RECORD","cryptographicSignature":False,
    }
    # This compares the user-reviewed record to the frozen scope. It does not authenticate the conversation.
    if canonical(review)!=canonical(expected_review):
        raise Refusal("CHATGPT_REVIEW_INVALID")
    receipt=canonical_record(user_approval,"USER_APPROVAL_INVALID")
    expires=receipt.get("expires")
    now=int(time.time())
    if type(expires) is not int or not now<expires<=now+300:
        raise Refusal("USER_APPROVAL_EXPIRED")
    expected_receipt={**scope,"role":"USER_APPROVAL","decision":"AUTHORIZE_CANARY",
                      "chatgptReviewSha256":sha(review_record),"expires":expires}
    if canonical(receipt)!=canonical(expected_receipt):
        raise Refusal("USER_APPROVAL_SCOPE_MISMATCH")
    return expires, {
        "taskId": TASK_ID, "runId": RUN_ID, "scopeSha256": expected_review["scopeSha256"],
        "candidateHead": candidate_head, "candidateManifestSha256": identity.manifest_sha256,
        "policySha256": policy_digest,
    }


def _verify_user(user_approval, user_mac, user_key, load_pins):
    if (type(user_key) is not bytearray or not 32 <= len(user_key) <= 1024
            or type(user_mac) is not str or not re.fullmatch(r"[0-9a-f]{64}", user_mac)
            or not hmac.compare_digest(hmac.new(user_key, user_approval, sha256).hexdigest(), user_mac)):
        raise Refusal("USER_APPROVAL_INVALID")
    pins = load_pins()
    if (type(pins) is not dict or set(pins) != {"USER"} or type(pins["USER"]) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", pins["USER"])
            or not hmac.compare_digest(sha(user_key), pins["USER"])):
        raise Refusal("USER_AUTHORITY_UNTRUSTED")


def _verified_module(name, path, expected):
    """Compile precisely the hashed bytes. Cached modules and .pyc cannot replace them."""
    cached = sys.modules.get(name)
    if cached is not None:
        if (getattr(cached, "__file__", None), getattr(cached, "_CANARY_SOURCE_HASH", None)) != (
            str(path), expected,
        ):
            raise Refusal("CANDIDATE_MODULE_ALREADY_LOADED")
        return cached
    try:
        with path.open("rb") as stream:
            raw = stream.read(131_073)
    except OSError:
        raise Refusal("CANDIDATE_MODULE_UNAVAILABLE") from None
    if len(raw) > 131_072 or sha(raw) != expected:
        raise Refusal("CANDIDATE_FILE_HASH_MISMATCH")
    try:
        code = compile(raw, str(path), "exec", dont_inherit=True)
    except (SyntaxError, ValueError):
        raise Refusal("CANDIDATE_MODULE_INVALID") from None
    module = ModuleType(name)
    module.__file__ = str(path)
    module._CANARY_SOURCE_HASH = expected
    sys.modules[name] = module
    try:
        exec(code, module.__dict__)
    except BaseException:
        del sys.modules[name]
        raise
    return module


@contextmanager
def _verified_identity():
    expected_runner = INSTALL_DIR / "app/evidence/canary/run_live_canary.py"
    if (Path(__file__) != expected_runner or Path(sys.executable) != INSTALL_DIR / "python/python.exe"
            or not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode):
        raise Refusal("CANDIDATE_EXECUTION_CONTEXT_UNTRUSTED")
    boundary, runtime_guard = (
        _verified_module(name, expected_runner.with_name(name + ".py"), digest)
        for name, digest in BOOTSTRAP_HASHES.items()
    )
    try:
        with runtime_guard.verified_runtime(expected_runner) as identity:
            yield identity, boundary
    except runtime_guard.IdentityError as error:
        raise Refusal(str(error)) from None


def _runtime_module(identity, name):
    relative = f"evidence/canary/{name}.py"
    return _verified_module(name, identity.application_root / relative, identity.file_sha256[f"app/{relative}"])


def approval_preflight(*, review_record, user_approval, user_mac):
    """Protected local admission only. The CLI does not call this and no transport is constructed."""
    with _verified_identity() as (identity, boundary):
        frozen = load_frozen(identity.application_root)
        replay = _runtime_module(identity, "replay_boundary")
        key_store = _runtime_module(identity, "user_key_store")
        try:
            expires, binding = _approval_scope(frozen, identity, review_record, user_approval,
                                               boundary.read_provider_policy)
            # Read the anchor without consuming it. SID and state root identity precede DPAPI.
            anchor = canonical_record(boundary.read_run_enrollment(), "CANARY_ENROLLMENT_INVALID")
            replay.validate_anchor(anchor, binding)
            state_root = boundary.current_state_root()
            with boundary.private_state_directory(state_root) as root_identity:
                replay.verify_state_root(anchor, root_identity)
                with key_store.read_user_key(state_root, anchor["principalSid"]) as key:
                    _verify_user(user_approval, user_mac, key, boundary.load_authority_pins)
                replay.claim_once(state_root, task_id=TASK_ID, run_id=RUN_ID,
                                  scope_sha256=binding["scopeSha256"], candidate_head=identity.head,
                                  manifest_sha256=identity.manifest_sha256, policy_sha256=binding["policySha256"],
                                  anchor=anchor, expires_at=expires)
        except (boundary.BoundaryError, replay.ReplayError, key_store.KeyError) as error:
            raise Refusal(str(error)) from None
        return {"status": "CLAIMED", "costUsd": "UNKNOWN_COST", "liveError": "LIVE_TRUST_REVIEW_PENDING"}


def authorize(*, review_record, user_approval, user_mac):
    return approval_preflight(review_record=review_record, user_approval=user_approval, user_mac=user_mac)


def runtime():
    pinned_bytes(ROOT/"llmall-ai-agent"/"merchant_slice",RUNTIME_HASHES,"RUNTIME_HASH_MISMATCH")
    sys.path.insert(0,str(ROOT/"llmall-ai-agent"))
    import httpx
    from langsmith import tracing_context
    from merchant_slice import model_provider as model
    from merchant_slice.reasoning import java_evidence_id, run_reasoning
    from merchant_slice.worker import Envelope, Report
    if (model.MODEL,model.ORIGIN,model.MAX_CALLS,model.MAX_INPUT,model.MAX_OUTPUT,model.LIVE_SECONDS)!=(
        MODEL,ENDPOINT,LIMITS["requests"],LIMITS["inputTokens"],LIMITS["outputTokens"],LIMITS["totalSeconds"]
    ):
        raise Refusal("RUNTIME_LIMIT_MISMATCH")
    return httpx,tracing_context,model,java_evidence_id,run_reasoning,Envelope,Report


def deny_sockets(event, args):
    if event in {"socket.connect","socket.bind"}:
        address=args[1]
        # Windows asyncio creates its wakeup socket pair on numeric loopback.
        if isinstance(address,tuple) and address[0] in {"127.0.0.1","::1"}:
            return
        raise Refusal("OFFLINE_NETWORK_DENIED")
    if event in {"socket.getaddrinfo","socket.gethostbyname","socket.gethostbyaddr","socket.getnameinfo",
                 "socket.sendto","socket.sendmsg"}:
        raise Refusal("OFFLINE_NETWORK_DENIED")


def no_http_transport(*_args,**_kwargs):
    raise Refusal("OFFLINE_HTTP_TRANSPORT_DENIED")


def tracked_provider(model, frozen, environment, telemetry, transport, *, approval_deadline=None):
    if type(transport) is not model.httpx.MockTransport:
        raise Refusal("MOCK_TRANSPORT_REQUIRED")
    class ObservedProvider(model.LiveProvider):
        async def _send(self, body, deadline):
            if approval_deadline is not None and int(time.time())>=approval_deadline:
                raise model.ModelFailure("DUAL_APPROVAL_EXPIRED")
            index=len(telemetry)
            if index>=len(frozen.bodies) or body!=frozen.bodies[index]:
                raise model.ModelFailure("FROZEN_WIRE_MISMATCH")
            item={"requestSha256":sha(body),"returnedModelId":None,"inputTokens":None,"outputTokens":None,
                  "usageTrust":"UNCONFIRMED","responseSha256":None}
            telemetry.append(item)
            start=time.monotonic()
            try:
                raw=await super()._send(body,deadline)
                item["responseSha256"]=sha(raw)
                return raw
            finally:
                item["latencyMs"]=round((time.monotonic()-start)*1000)

        def _response(self, response):
            item=telemetry[-1]
            reported=response.get("model")
            item["returnedModelId"]=reported if reported in (MODEL,VERSION,VERSION.lower()) else "UNRECOGNIZED"
            result=super()._response(response)
            item.update(inputTokens=response["usage"]["prompt_tokens"],outputTokens=response["usage"]["completion_tokens"],
                        usageTrust="VALIDATED_PROVIDER_USAGE")
            return result

    return ObservedProvider(TASK_ID,RUN_ID,environment=environment,transport=transport)


def synthetic_environment(frozen):
    # Ephemeral and local to code paths that explicitly supply MockTransport.
    secret=uuid4().hex
    proof=canonical({"task":TASK_ID,"run":RUN_ID,"model":MODEL,"purpose":"SYNTHETIC_ONLY",
                    "expires":int(time.time())+60,"plan_sha256":PLAN_SHA,"request_sha256":list(frozen.digests)})
    return {"MERCHANT_MODEL_LIVE_ENABLED":"1",PROVIDER_APPROVAL:proof.decode(),
            PROVIDER_APPROVAL+"_MAC":hmac.new(secret.encode(),proof,sha256).hexdigest(),
            PROVIDER_APPROVAL+"_SECRET":secret,KEY:"offline-fixture-"+uuid4().hex}


def validate_report(frozen, report, envelope, Report):
    checked=Report.model_validate(report)
    data=frozen.fixture
    actual=[{"shop_id":item["shop_id"],"kind":item["kind"],"evidence_ids":item["evidence_ids"]}
            for item in report["findings"]]
    coverage=[{"shop_id":row["shop_id"],"metric":row["metric"],"status":row["status"],"evidence_id":row["id"]}
              for shop in envelope.shops for row in data["toolResponses"][shop]["items"]
              if row["metric"] in {"uv_period","exact_paid_orders","review_samples"}]
    if (checked.task_id!=envelope.task_id or checked.run_id!=envelope.run_id
        or checked.generation_id!=envelope.generation_id or checked.fence!=envelope.fence
        or checked.start!=envelope.start or checked.end!=envelope.end
        or report["shops"]!=list(data["toolResponses"].values())
        or report["question"]!=frozen.manifest["originalQuestion"] or report["plan"]!=frozen.manifest["expectedAnalysisPlan"]
        or report["intent"]!={"focus":["OVERVIEW"],"window":"PREVIOUS_SEVEN_DAYS","store_count":3}
        or actual!=data["expectedValidatedFindings"] or len(coverage)!=9 or report["coverage_warnings"]!=coverage):
        raise Refusal("REPORT_GOLD_MISMATCH")
    return [{"store":"S1","kind":"COUPON_GAP"}],len(coverage)


def run_frozen(frozen, rt, *, environment, transport, case=None):
    httpx,tracing_context,model,evidence_id,run_reasoning,Envelope,Report=rt
    fixture=frozen.fixture
    envelope=Envelope(task_id=TASK_ID,run_id=RUN_ID,generation_id=fixture["generationId"],fence=fixture["fence"],
                      shops=list(fixture["storeAliases"].values()),start=fixture["start"],end=fixture["end"],
                      question=frozen.manifest["originalQuestion"],tool_base=LOCAL,tool_token=uuid4().hex,
                      checkpoint_base=LOCAL,checkpoint_token=uuid4().hex)
    reads,checkpoints=[],[]
    telemetry=[]
    provider=tracked_provider(model,frozen,environment,telemetry,transport)

    def synthetic_io(request):
        if request.method=="GET" and len(reads)<3:
            shop=envelope.shops[len(reads)]
            if (str(request.url)!=f"{LOCAL}/internal/merchant-agent/tools/{shop}"
                or request.headers.get("X-Merchant-Permit")!=envelope.tool_token):
                raise Refusal("SYNTHETIC_TOOL_SCOPE_MISMATCH")
            reads.append(shop)
            response=deepcopy(fixture["toolResponses"][shop])
            if case=="evidence_drift" and len(reads)==1:
                row=next(row for row in response["items"] if row["metric"]=="coupon_claimed")
                row["value"]+=1
                row["id"]=evidence_id(envelope.start,envelope.end,row)
            return httpx.Response(200,json=response)
        if (request.method=="POST" and str(request.url)==f"{LOCAL}/checkpoint/{RUN_ID}" and reads==envelope.shops
            and not checkpoints and request.headers.get("X-Checkpoint-Permit")==envelope.checkpoint_token):
            # Refuse the simulated write as well if the unchanged graph produced a different gold result.
            report=strict_object(request.content)
            validate_report(frozen,report,envelope,Report)
            checkpoints.append(report)
            return httpx.Response(200,json={"checkpoint_id":fixture["syntheticCheckpointId"]})
        raise Refusal("SYNTHETIC_CHECKPOINT_SCOPE_MISMATCH")

    result={"mode":"DRY_RUN","status":"REJECTED","taskId":TASK_ID,"runId":RUN_ID,"modelAlias":MODEL,
            "frozenRequestSha256":list(frozen.digests),"evidenceValidation":"NOT_COMPLETED",
            "reportValidation":"NOT_COMPLETED","businessReportPublished":False}
    try:
        with tracing_context(enabled=False),httpx.Client(transport=httpx.MockTransport(synthetic_io),
                trust_env=False,follow_redirects=False) as client:
            run=run_reasoning(envelope,client,provider)
        report=run["report"]
        findings,count=validate_report(frozen,report,envelope,Report)
        if checkpoints!=[report] or run["saved_checkpoint"]!=fixture["syntheticCheckpointId"] or len(telemetry)!=2:
            raise Refusal("CHECKPOINT_VALIDATION_FAILED")
        result.update(status="PASS",error=None,findings=findings,coverageWarningCount=count,
                      evidenceValidation="PASS",reportValidation="PASS")
    except (Refusal,model.ModelFailure) as exc:
        result["error"]=str(exc) if isinstance(exc,Refusal) else exc.code
        if result["error"]=="REPORT_GOLD_MISMATCH":
            result.update(evidenceValidation="PASS",reportValidation="FAILED")
    except KeyboardInterrupt:
        result["error"]="CANARY_INTERRUPTED"
    except Exception:
        result["error"]="RUNNER_INTERNAL_ERROR"
    requests=provider.usage.requests
    unknown=provider.usage.estimated_usd=="UNKNOWN_COST" or requests!=len(telemetry) or any(
        item["usageTrust"]!="VALIDATED_PROVIDER_USAGE" for item in telemetry)
    for item in telemetry:
        if item["usageTrust"]=="VALIDATED_PROVIDER_USAGE":
            item["usageTrust"]="SIMULATED"
    result.update(modelRequests=requests,realModelRequests=0,actualBilledUsd="0.00",
                  returnedModelIds=[item["returnedModelId"] for item in telemetry],requests=telemetry,
                  toolReads=len(reads),simulatedCheckpointWrites=len(checkpoints),
                  inputTokens=provider.usage.input_tokens,outputTokens=provider.usage.output_tokens,
                  usageTrust="UNKNOWN_COST" if unknown else "NO_REQUEST" if requests==0 else
                             "SIMULATED",
                  costUsd="UNKNOWN_COST" if unknown else provider.usage.estimated_usd)
    return result


def dry_run(frozen,case=None):
    rt=runtime()
    httpx=rt[0]
    mocked_calls=0
    def model_reply(request):
        nonlocal mocked_calls
        if str(request.url)!=ENDPOINT or request.method!="POST" or mocked_calls>=2:
            raise Refusal("MOCK_MODEL_SCOPE_MISMATCH")
        index=mocked_calls
        mocked_calls+=1
        if case=="timeout":
            raise httpx.ReadTimeout("synthetic timeout",request=request)
        if index==0:
            content=frozen.manifest["scopeValidAlternateIntent" if case=="plan_drift" else "expectedIntent"]
        else:
            content={"findings":[]} if case=="wrong_gold" else frozen.fixture["expectedSyntheticFindings"]
        return httpx.Response(200,json={"model":VERSION,"usage":{"prompt_tokens":170,"completion_tokens":30},
            "choices":[{"finish_reason":"stop","message":{"content":canonical(content).decode()}}]})
    with patch.object(httpx.HTTPTransport,"handle_request",no_http_transport), patch.object(
        httpx.AsyncHTTPTransport,"handle_async_request",no_http_transport
    ):
        result=run_frozen(frozen,rt,
            environment=synthetic_environment(frozen),transport=httpx.MockTransport(model_reply),case=case)
    return result


@contextmanager
def secure_directory(path):
    boundary=sibling("windows_boundary")
    try:
        with boundary.private_state_directory(path):
            yield path
    except boundary.BoundaryError:
        raise Refusal("CANARY_STATE_UNSAFE") from None


def write_once(path,data):
    fd=os.open(path,os.O_WRONLY|os.O_EXCL|os.O_CREAT|getattr(os,"O_BINARY",0),0o600)
    with os.fdopen(fd,"wb") as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())


def retain_response(directory,index,raw,sensitive):
    meta={"responseSha256":sha(raw),"retained":False}
    patterns=(rb"\b(?:Bearer\s+[^\s\"]{15,}|sk-(?:proj-)?[A-Za-z0-9_-]{24,})",
              rb"-----BEGIN [A-Z ]*PRIVATE KEY-----")
    # Scan byte and JSON-escaped representations of the explicitly supplied secrets.
    if any(value and (value.encode() in raw or canonical(value)[1:-1] in raw) for value in sensitive) or any(
        re.search(pattern,raw,re.I) for pattern in patterns
    ):
        return meta
    with secure_directory(directory) as validated:
        write_once(validated/f"response-{index:02d}.json",raw)
    return {**meta,"retained":True}


def live_run(_frozen,_environment):
    # Host enrollment and explicit approval are outside this phase. Configuration cannot clear this gate.
    raise Refusal("LIVE_TRUST_REVIEW_PENDING")


def main(argv=None, *, environment=None):
    class SafeParser(argparse.ArgumentParser):
        def error(self,_message):
            raise Refusal("COMMAND_INVALID")

    parser=SafeParser(description=__doc__,allow_abbrev=False)
    parser.add_argument("--execute-live",action="store_true")
    parser.add_argument("--task-id")
    parser.add_argument("--run-id")
    parser.add_argument("--request-01-sha256")
    parser.add_argument("--request-02-sha256")
    try:
        args=parser.parse_args(argv)
    except Refusal:
        print(canonical({"status":"REJECTED","error":"COMMAND_INVALID","realModelRequests":0}).decode())
        return 2
    mode="LIVE" if args.execute_live else "DRY_RUN"
    confirmation=(args.task_id,args.run_id,args.request_01_sha256,args.request_02_sha256)
    try:
        frozen=load_frozen(ROOT)
        if args.execute_live:
            if confirmation!=(TASK_ID,RUN_ID,*frozen.digests):
                raise Refusal("CONFIRMATION_MISMATCH")
            result=live_run(frozen,environment)
        else:
            if any(item is not None for item in confirmation):
                raise Refusal("CONFIRMATION_REQUIRES_LIVE")
            sys.addaudithook(deny_sockets)
            result=dry_run(frozen)
            result.update(networkGuard="EXTERNAL_NETWORK_DENIED")
    except Refusal as error:
        result={"mode":mode,"status":"REJECTED","error":str(error),"realModelRequests":0,
                "businessReportPublished":False,"approvalState":WAITING}
    print(canonical(result).decode())
    return 0 if result["status"]=="PASS" else 2


if __name__=="__main__":
    sys.exit(main())
