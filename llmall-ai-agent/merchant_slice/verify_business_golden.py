"""Offline fixture harness using the real reasoning workflow and mock transport."""
import json
from pathlib import Path
from datetime import date
import sys
from uuid import UUID

import httpx

from .business_golden import GOLD, QUESTION, assert_gold, domain_metrics, fixture
from .model_provider import MockProvider, ModelFailure
from .reasoning import java_evidence_id, run_reasoning
from .worker import Envelope


def execute(source, bad=None, provider=None):
    identifiers = list(source["shops"])
    env = Envelope(task_id=UUID(int=1),run_id=UUID(int=2),generation_id=UUID(int=3),
        fence=7,start=date.fromisoformat(source["start"]),end=date.fromisoformat(source["end"]),shops=identifiers,
        question=QUESTION,tool_base="http://127.0.0.1:1234",checkpoint_base="http://127.0.0.1:1235",
        tool_token="synthetic-transport-token-123456789",checkpoint_token="synthetic-transport-token-123456789")
    saved=[]
    tools=[]
    def dispatch(req):
        if req.method=="POST":
            assert req.url.path==f"/checkpoint/{env.run_id}" and req.url.port==1235
            saved.append(json.loads(req.content))
            return httpx.Response(200,json={"checkpoint_id":"0d514183-594f-41c3-9f9e-111b1a474743"})
        assert req.method=="GET" and req.url.port==1234 and req.url.path.startswith("/internal/merchant-agent/tools/")
        shop=req.url.path.rsplit("/",1)[-1]
        tools.append(shop)
        rows=[dict(row,shop_id=shop) for domain in domain_metrics(source,shop).values() for row in domain]
        rows.append(dict(source="llmall-search-service",metric="unavailable_search",shop_id=shop,
                         status="UNAVAILABLE",value=None,unit="COUNT",note="fixture unavailable"))
        if bad=="missing":
            rows.pop(0)
        for row in rows:
            row["id"]=java_evidence_id(env.start,env.end,row)
        if bad=="forged":
            rows[0]["value"]+=1
        if bad=="wrong-owner":
            rows[0]["shop_id"]="909"
            rows[0]["id"]=java_evidence_id(env.start,env.end,rows[0])
        return httpx.Response(200,json=dict(shop_id=shop,shop_name="合成门店 "+shop,start=source["start"],end=source["end"],items=rows))
    with httpx.Client(transport=httpx.MockTransport(dispatch),trust_env=False) as client:
        try:
            report=run_reasoning(env,client,provider or MockProvider())["report"]
        except ModelFailure as failure:
            assert not saved
            return failure.code
    assert saved==[report] and tools==identifiers
    return report


def main(output):
    output.mkdir(exist_ok=False)
    cases={}
    for case in GOLD:
        source=fixture(case,date(2026,11,25))
        report=execute(source)
        assert_gold(report,source)
        (output/f"{case}-source.json").write_text(json.dumps(source,ensure_ascii=False,indent=2),encoding="utf8")
        (output/f"{case}-report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
        cases[case]={"expected":GOLD[case],"actual":[[r["shop_id"],r["kind"]] for r in report["findings"]],
                     "warnings":len(report["coverage_warnings"]),"checkpointBodyMatchesReport":True}
    alt=fixture("B5",date(2026,11,25),("4001","4002","4003"))
    assert_gold(execute(alt),alt)
    changed=fixture("B5",date(2026,11,25),normalize=True)
    assert_gold(execute(changed),changed,GOLD["B5"][1:])
    source=fixture("B1",date(2026,11,25))
    assert all(execute(source,x)=="EVIDENCE_INVALID" for x in ("missing","forged","wrong-owner"))
    class FabricatedReference(MockProvider):
        def complete(self, stage, payload):
            result=super().complete(stage,payload)
            if stage=="findings":
                result["findings"][0]["evidence"][0]="E999"
            return result
    assert execute(source,provider=FabricatedReference())=="FINDINGS_INVALID"
    (output/"RESULTS.json").write_text(json.dumps({"cases":cases,"counterexamples":{
        "changedIds":True,"changedMetric":True,"missingEvidenceRejected":True,"forgedEvidenceRejected":True,
        "crossStoreEvidenceRejected":True,"fabricatedEvidenceReferenceRejected":True,"realModelRequests":0}},ensure_ascii=False,indent=2),
        encoding="utf8")


if __name__=="__main__":
    main(Path(sys.argv[1]))
