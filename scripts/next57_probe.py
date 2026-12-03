"""Exercise the real isolated Gateway, task, replay, approval and trade APIs."""
from hashlib import sha256
import json
from pathlib import Path
import secrets
import sys
import time
from uuid import UUID

import httpx

ROOT = Path("/repo")
TOP = Path("/session")
sys.path.insert(0, str(ROOT/"llmall-ai-agent/merchant_slice"))
sys.path.insert(0, str(ROOT/"scripts/next56"))
from marketing_contract import EXTENSION, decode
from marketing_model_contract import ASSUMPTIONS, EFFECT, OUTPUT_VERSION, UNCERTAINTY, project_input
from marketing_projection import canonical, hashed
from marketing_replay_provider import FIXTURE_VERSION, fixture_envelope, request_binding
from exercise_trade import run


def key():
    return str(UUID(int=(int(time.time()*1000)<<80)|(7<<76)|(secrets.randbits(12)<<64)|(2<<62)|secrets.randbits(62)))


def dump(name, value):
    (TOP/name).write_bytes(canonical(value))


def check(response, status, name):
    if response.status_code not in status:
        raise RuntimeError(f"{name}: HTTP {response.status_code}: {response.text[:300]}")
    return response.json() if response.content.strip() else None


def seal(report):
    fixture = TOP/"fixture"
    settings = json.loads((fixture/"fixture-config.json").read_bytes())
    sys.path.insert(0,str(fixture/"frozen"))
    from strategy import recommend
    extension = report[EXTENSION]
    projection = decode({k:v for k,v in report.items() if k != EXTENSION}, extension, settings["datasetHash"])
    strategy = [recommend(row["diagnosis"]) for row in projection["stores"]]
    request = project_input(projection,strategy,hashed(report),extension["projectionSha256"])
    outputs = []
    for store in request["stores"]:
        priority = {"707":"REVIEW_DISCOUNT_EXPOSURE","708":"REVIEW_PUBLISHED_TRAFFIC","709":"REVIEW_REFUNDS"}
        options = store["reasonOptions"]
        if not options:
            continue
        option = next((item for item in options if item["code"] == priority[store["shopId"]]), options[0])
        outputs.append({"shopId":store["shopId"],"diagnosisSummary":store["diagnosisSummary"],
            "selectedStrategyType":next(iter(store["allowedStrategies"]),None),"rationale":option["code"],
            "evidenceRefs":option["evidenceRefs"],"expectedEffect":EFFECT,"assumptions":list(ASSUMPTIONS),
            "riskAnalysis":["NO_REAL_COLLECTION_TIME",*option["requiredRisks"]],
            "recommendedActions":option["actions"],"uncertainty":UNCERTAINTY})
    binding=request_binding(request)
    raw=canonical({"fixtureVersion":FIXTURE_VERSION,"responses":{
        binding["inputHash"]:fixture_envelope({"schemaVersion":OUTPUT_VERSION,"stores":outputs})}})
    (TOP/"replay"/"fixture.json").write_bytes(raw)
    settings["marketingReplay"]={"archive":"/frozen-adapter.zip","fixture":"/replay/fixture.json",
            "fixtureSha256":sha256(raw).hexdigest(),"scratch":"/replay"}
    tmp=fixture/"pending.json"
    tmp.write_bytes(canonical(settings))
    tmp.replace(fixture/"fixture-config.json")
    dump("REPLAY-BINDING.json", {"mode":"DETERMINISTIC_SYNTHETIC_REPLAY","inputHash":binding["inputHash"],
            "requestId":binding["requestId"],"source":request["publication"],"fixtureHash":sha256(raw).hexdigest()})


def main():
    trace=[]
    with httpx.Client(base_url="http://gateway:8080", timeout=16, trust_env=False) as http:
        def login(name):
            for _ in range(70):
                try:
                    reply=http.post("/users/login",json={"username":name,"password":"123456"})
                    if reply.status_code==200:
                        return reply.json()["accessToken"]
                    if reply.status_code not in (502,503,504):
                        return check(reply,{200},"login")
                except httpx.TransportError:
                    pass
                time.sleep(.5)
            raise RuntimeError("Gateway login remained unavailable")
        owner=login("next56-fixture-owner")
        manager=login("next56-fixture-buyer2")

        def api(verb,path,label,body=None,token=owner,status=(200,),idem=None):
            headers={"Authorization":token}
            if idem:
                headers["Idempotency-Key"]=idem
            response=http.request(verb,path,json=body,headers=headers)
            trace.append({"step":label,"method":verb,"path":path,"status":response.status_code,
                          "requestId":response.headers.get("x-trace-id")})
            dump("TRACE-HTTP.json",trace)
            return check(response,set(status),label)

        command={"shopIds":["707","708","709"],"question":"请比较最近七天的门店流量、支付和优惠券使用，分析经营差异",
                 "marketingFixture":"NEXT53-SYNTHETIC-V1"}
        api("POST","/merchant-agent/tasks","DENY_FOUR_SHOP_SCOPE",
            {**command,"shopIds":["707","708","709","710"]}, status=(400,), idem=key())
        api("POST","/merchant-agent/tasks","DENY_UNKNOWN_FIXTURE",
            {**command,"marketingFixture":"UNREGISTERED-NEXT57"}, status=(400,), idem=key())
        browser_task=TOP/"BROWSER-TASK.json"
        task=json.loads(browser_task.read_bytes())["taskId"]
        task_path=f"/merchant-agent/tasks/{task}"
        for _ in range(75):
            result=api("GET",task_path,"CHECKPOINT_RESUME")
            state=result["state"]
            if state=="SUCCEEDED":
                break
            if state in {"FAILED","UNKNOWN","CANCELED","CANCELLED"}:
                raise RuntimeError("Worker task terminal state: "+state)
            time.sleep(.5)
        else:
            raise RuntimeError("Worker task not published")
        report=result["report"]
        assert report["task_id"]==task and len(report["shops"])==3
        dump("REPORT.json",report)
        seal(report)
        p=task_path+"/proposals"
        proposal_set=api("POST",p,"GENERATE_AND_VALIDATE_PROPOSAL",{},idem=key())
        regenerated=api("GET",p,"RELOAD_EXISTING_PROPOSALS")
        assert proposal_set==regenerated
        proposal=next(row for row in proposal_set["proposals"] if row["shopId"]=="708")
        assert proposal["status"]=="WAITING_SIMULATED_REVIEW"
        assert proposal["content"]["modelDecision"]["status"]=="MODEL_REPLAYED"
        dump("PROPOSALS.json",proposal_set)
        proposal_path="/merchant-agent/proposals/"+proposal["proposalId"]
        campaign_path=proposal_path+"/synthetic-campaign"
        version=proposal["version"]
        decision={"version":version,"acknowledged":True,"decision":"APPROVE"}
        api("POST",campaign_path,"DENY_PUBLISH_BEFORE_APPROVAL",{"version":version},status=(409,))
        api("POST",proposal_path+"/decision","DENY_MANAGER",decision,token=manager,status=(403,404),idem=key())
        api("POST",proposal_path+"/decision","DENY_STALE_VERSION",{**decision,"version":version+1},status=(409,422),idem=key())
        idem=key()
        approved=api("POST",proposal_path+"/decision","CURRENT_OWNER_APPROVE",decision,idem=idem)
        duplicate=api("POST",proposal_path+"/decision","OWNER_APPROVAL_REPLAY",decision,idem=idem)
        assert approved==duplicate
        approval=next(e for row in approved["proposals"] if row["proposalId"]==proposal["proposalId"] for e in row["audit"]
                      if e["eventType"]=="SIMULATED_APPROVED")
        dump("OWNER-APPROVAL.json",{"taskId":task,"proposalId":proposal["proposalId"],"approval":approval})
        api("POST",proposal_path+"/simulate","OWNER_DRY_RUN",{"version":version},idem=key())
        publication=api("POST",campaign_path,"PUBLISH_CAMPAIGN",{"version":version})
        assert publication==api("POST",campaign_path,"PUBLISH_REPLAY",{"version":version})
        binding=publication["taskBinding"]
        assert binding["taskId"]==task and binding["runId"]==report["run_id"]
        assert binding["reportId"]==proposal_set["source"]["checkpointId"]
        assert proposal_set["source"]["reportHash"]==hashed(report)
        assert binding["ownerDecisionId"]==approval["eventId"]
        trade=run(publication["voucherId"],"708",item_id="570708",owner=owner,verify_balances=True)
        dump("CAMPAIGN-EXECUTION.json",{"publication":publication,"orders":trade})
        review=api("GET",campaign_path,"MONITOR_EVALUATE_FINISH")
        assert review["taskBinding"]==binding and review["campaignId"]==publication["campaignId"]
        assert review["metrics"]==dict(claims=2,orders=2,payments=2,redemptions=1,refunds=1,restored=1)
        assert review["effectStatus"]=="OBSERVATIONAL_ONLY"
        dump("CAMPAIGN-REVIEW.json",review)
        api("POST","/shops/708/staff","ADD_SYNTHETIC_REPLACEMENT_OWNER",{"userId":"5601","role":"OWNER"},status=(200,204))
        replacement=login("next56-fixture-buyer1")
        staff_path="/shops/708/staff/5603"
        api("PUT",staff_path,"REVOKE_CURRENT_OWNER",{"role":"STAFF"},token=replacement,status=(200,204))
        try:
            api("POST",campaign_path,"DENY_PUBLICATION_AFTER_REVOKE",{"version":version},status=(403,404))
            api("GET",campaign_path,"DENY_REVIEW_AFTER_REVOKE",status=(403,404))
        finally:
            api("PUT",staff_path,"RESTORE_SYNTHETIC_FIXTURE_ROLE",{"role":"OWNER"},token=replacement,status=(200,204))
        dump("E2E-TRACE.json",{"taskBinding":binding,"graph":review["trace"],
              "analysisEvidenceIds":[item["id"] for shop in report["shops"] for item in shop["items"]],
              "proposalId":proposal["proposalId"],"campaignId":review["campaignId"],"reviewId":review["reviewId"],
              "orders":trade,"requests":trace})


if __name__=="__main__":
    if sys.argv[1:] == ["--ready"]:
        with httpx.Client(timeout=3,trust_env=False) as http:
            urls = ("http://shop:8080/actuator/health", "http://trade:8080/actuator/health",
                    "http://promotion:8080/actuator/health", "http://content:8080/actuator/health",
                    "http://pay:8086/actuator/health", "http://item:8081/actuator/health",
                    "http://broker:8100/", "http://frontend:8080/")
            until=time.monotonic()+100
            while time.monotonic() < until:
                try:
                    if (all(http.get(url).status_code in (200,404,503) for url in urls)
                            and http.post("http://frontend:8080/api/users/login",json={}).status_code in (400,401,422)):
                        print("NEXT57 business endpoints ready")
                        break
                except httpx.TransportError:
                    pass
                time.sleep(.5)
            else:
                raise RuntimeError("NEXT57 gateway or fixture services unavailable")
    else:
        main()
