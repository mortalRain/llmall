"""Only offline MockTransport and LIVE rejection tests. No real environment is inspected."""
from contextlib import nullcontext
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

# Load the reviewed sibling explicitly. Collection is independent of pytest's import mode and CWD.
_spec = spec_from_file_location("next40_canary_runner", Path(__file__).with_name("run_live_canary.py"))
assert _spec is not None and _spec.loader is not None
runner = module_from_spec(_spec)
sys.modules[_spec.name] = runner
_spec.loader.exec_module(runner)


@pytest.fixture
def frozen():
    return runner.load_frozen(runner.ROOT)


def confirmations(frozen):
    return ["--execute-live", "--task-id", frozen.manifest["taskId"], "--run-id", frozen.manifest["runId"],
            "--request-01-sha256", frozen.digests[0], "--request-02-sha256", frozen.digests[1]]


class NoKey(dict):
    def get(self, key, default=None):
        assert key != "MERCHANT_MODEL_KEY", "credentials must follow approvals"
        return super().get(key, default)


def test_dry_cli_with_strict_socket_guard():
    launcher=("import runpy,sys; ns=runpy.run_path(sys.argv[1]); "
              "denied=type('Guard',(dict,),{'get':lambda *a: (_ for _ in ()).throw(AssertionError())}); "
              "sys.exit(ns['main']([],environment=denied()))")
    safe_environment={key:os.environ[key] for key in ("SystemRoot","WINDIR","TMP","TEMP") if key in os.environ}
    result=subprocess.run([sys.executable,"-I","-B","-c",launcher,str(Path(runner.__file__))],
                          capture_output=True,check=False,env=safe_environment)
    assert result.returncode==0,(result.stdout,result.stderr)
    report=json.loads(result.stdout)
    assert report["mode"]=="DRY_RUN" and report["status"]=="PASS"
    assert report["networkGuard"]=="EXTERNAL_NETWORK_DENIED"
    assert report["realModelRequests"]==0 and report["simulatedCheckpointWrites"]==1
    assert report["coverageWarningCount"]==9
    assert report["findings"]==[{"store":"S1","kind":"COUPON_GAP"}]
    assert report["usageTrust"]=="SIMULATED"


def test_external_socket_has_no_offline_route():
    with pytest.raises(runner.Refusal,match="OFFLINE_NETWORK_DENIED"):
        runner.deny_sockets("socket.connect",(None,("192.0.2.1",443)))
    with pytest.raises(runner.Refusal,match="OFFLINE_NETWORK_DENIED"):
        runner.deny_sockets("socket.getaddrinfo",("example.invalid",443))
    with pytest.raises(runner.Refusal,match="OFFLINE_HTTP_TRANSPORT_DENIED"):
        runner.no_http_transport()
    runner.deny_sockets("socket.connect",(None,("127.0.0.1",10345)))


def test_live_refusal_never_constructs_transport_or_reads_key(monkeypatch, frozen, capsys):
    def must_not_run(*_args,**_kw):
        pytest.fail("any provider or transport creation is forbidden on this refusal path")
    monkeypatch.setattr(runner,"runtime",must_not_run)
    env=NoKey({"MERCHANT_MODEL_LIVE_ENABLED":"1"})
    code=runner.main(confirmations(frozen),environment=env)
    output=json.loads(capsys.readouterr().out)
    assert code==2 and output["error"]=="LIVE_TRUST_REVIEW_PENDING"
    assert output["realModelRequests"]==0


def test_trust_closure_refuses_live_before_any_approval_or_state_io(monkeypatch, frozen, capsys):
    def forbidden(*_args,**_kwargs):
        pytest.fail("phase gate must precede approval, credential, state and provider access")
    for name in ("authorize","approval_preflight","runtime","tracked_provider"):
        monkeypatch.setattr(runner,name,forbidden)
    class NoEnv:
        get=forbidden
    assert runner.main(confirmations(frozen),environment=NoEnv())==2
    reply=json.loads(capsys.readouterr().out)
    assert reply["error"]=="LIVE_TRUST_REVIEW_PENDING" and reply["realModelRequests"]==0
    with pytest.raises(runner.Refusal,match="LIVE_TRUST_REVIEW_PENDING"):
        runner.live_run(frozen,NoEnv())


def test_windows_mutation_policy_checks_open_existing_without_following_leaf_links():
    boundary=runner.sibling("windows_boundary")
    assert {0x2,0x4,0x10,0x40,0x100,0x10000,0x40000,0x80000} <= set(boundary.WINDOWS_TRUST_DIRECTORY_MASKS)
    assert {0x2,0x4,0x10,0x100,0x10000,0x40000,0x80000} <= set(boundary.WINDOWS_TRUST_FILE_MASKS)
    assert boundary.WINDOWS_OPEN_EXISTING==3
    assert boundary.WINDOWS_TRUST_OPEN_FLAGS & 0x00200000


@pytest.mark.parametrize("index",[2,4,6,8])
def test_wrong_cli_confirmation_refuses_before_env(frozen,index,monkeypatch,capsys):
    args=confirmations(frozen)
    args[index]="incorrect"
    class NoEnv:
        def get(self,*_args):
            pytest.fail("wrong confirmation must short-circuit")
    assert runner.main(args,environment=NoEnv())==2
    assert json.loads(capsys.readouterr().out)["error"]=="CONFIRMATION_MISMATCH"


def test_no_execute_flag_does_not_turn_confirmations_into_live(frozen,monkeypatch,capsys):
    monkeypatch.setattr(runner,"runtime",lambda:pytest.fail("no runtime needed"))
    assert runner.main(confirmations(frozen)[1:],environment=NoKey())==2
    assert json.loads(capsys.readouterr().out)["error"]=="CONFIRMATION_REQUIRES_LIVE"


@pytest.mark.parametrize("case,reason,reads,attempts",[
    ("plan_drift","MODEL_LIVE_UNAUTHORIZED",0,1),
    ("evidence_drift","MODEL_LIVE_UNAUTHORIZED",3,1),
    ("timeout","MODEL_TIMEOUT_UNKNOWN",0,1),
    ("wrong_gold","REPORT_GOLD_MISMATCH",3,2),
])
def test_mock_failure_never_checkpoints(frozen,case,reason,reads,attempts):
    result=runner.dry_run(frozen,case=case)
    assert result["status"]=="REJECTED" and result["error"]==reason
    assert result["modelRequests"]==attempts and result["toolReads"]==reads
    assert result["simulatedCheckpointWrites"]==0 and result["realModelRequests"]==0
    if case=="timeout":
        assert result["costUsd"]=="UNKNOWN_COST"


def test_secondary_role_expiry_is_enforced_before_transport(frozen):
    def forbidden(_request):
        pytest.fail("expired role approvals must block transport")
    rt=runner.runtime()
    provider=runner.tracked_provider(rt[2],frozen,runner.synthetic_environment(frozen),[],
                                     rt[0].MockTransport(forbidden),approval_deadline=0)
    payload=runner.strict_object(runner.strict_object(frozen.bodies[0])["messages"][1]["content"])
    with pytest.raises(rt[2].ModelFailure,match="DUAL_APPROVAL_EXPIRED"):
        provider.complete("plan",payload)


def test_unrecognized_cli_arguments_are_not_echoed(capsys):
    value="synthetic-argument-must-not-appear"
    for args in (["--unknown",value],["--execute-liv"]):
        assert runner.main(args,environment=NoKey())==2
        output=capsys.readouterr()
        assert output.err=="" and value not in output.out
        assert json.loads(output.out)["error"]=="COMMAND_INVALID"


def test_success_records_both_frozen_hashes_and_usage(frozen):
    result=runner.dry_run(frozen)
    assert [x["requestSha256"] for x in result["requests"]]==list(frozen.digests)
    assert result["returnedModelIds"]==["DeepSeek-V4.1-Flash-1017"]*2
    assert result["inputTokens"]==340 and result["outputTokens"]==60
    assert result["evidenceValidation"]==result["reportValidation"]=="PASS"
    assert all(type(r["latencyMs"]) is int for r in result["requests"])


@pytest.mark.parametrize("path",["decisions/LIVE-REQUEST-HASHES.json",
    "evidence/canary/REQUEST-01-PLAN.json","evidence/canary/REQUEST-02-FINDINGS.json",
    "evidence/canary/SYNTHETIC-STORES.json"])
def test_frozen_asset_mutation_fails_before_runtime(tmp_path,path):
    for relative in runner.FROZEN_HASHES:
        destination=tmp_path/relative
        destination.parent.mkdir(parents=True,exist_ok=True)
        raw=(runner.ROOT/relative).read_bytes()
        destination.write_bytes(raw+(b"\n" if path==relative else b""))
    with pytest.raises(runner.Refusal,match="FROZEN_HASH_MISMATCH"):
        runner.load_frozen(tmp_path)


def test_offline_runner_has_no_legacy_unanchored_claim_entry():
    assert not hasattr(runner, "claim_once")


def test_raw_retention_never_writes_matching_secret(tmp_path,monkeypatch):
    monkeypatch.setattr(runner,"secure_directory",nullcontext)
    protected="test-secret-value-with-sufficient-entropy"
    retained=runner.retain_response(tmp_path,1,b'{"raw":"'+protected.encode()+b'"}',[protected])
    assert retained["retained"] is False and not list(tmp_path.iterdir())
    retained=runner.retain_response(tmp_path,2,b'{"value":"synthetic safe response"}',[protected])
    assert retained["retained"] is True
    assert (tmp_path/"response-02.json").read_bytes()==b'{"value":"synthetic safe response"}'
