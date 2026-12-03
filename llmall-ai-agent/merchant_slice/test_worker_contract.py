import json
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from .worker import Envelope, run


def envelope():
    return Envelope(task_id=uuid4(),run_id=uuid4(),generation_id=uuid4(),fence=4,shops=["101","202","303"],
                    start="2026-11-10",end="2026-11-17",tool_base="http://127.0.0.1:17777",tool_token="A"*32,
                    checkpoint_base="http://127.0.0.1:18338",checkpoint_token="B"*32)


def tool(shop,mode):
    metric={"id":f"{int(shop):064x}","shop_id":shop,"source":"llmall-shop-service","metric":"pv_7d",
            "status":"UNAVAILABLE","value":None,"unit":"COUNT","note":"missing row"}
    if mode=="bad_number":
        metric["value"]=1
    return {"shop_id":shop,"shop_name":"fixture "+shop,"start":"2026-11-10","end":"2026-11-17","items":[metric]}


def transport(calls,mode="normal"):
    def respond(request):
        calls.append((request.method,request.url.path))
        if request.method=="POST":
            output=json.loads(request.content)
            assert len(output["shops"])==3
            return httpx.Response(200,json={"checkpoint_id":str(uuid4())})
        if mode=="timeout":raise httpx.ReadTimeout("test tool timeout",request=request)
        shop=request.url.path.split("/")[-1]
        return httpx.Response(200,json=tool(shop,mode))
    return httpx.MockTransport(respond)


def test_graph_is_bounded_and_preserves_missing_data():
    calls=[]
    with httpx.Client(transport=transport(calls)) as http:
        result=run(envelope(),http)
    assert [method for method,_ in calls]==["GET","GET","GET","POST"]
    assert all(s["items"][0]["value"] is None for s in result["report"]["shops"])
    assert len(result["report"]["findings"])==3


def test_pydantic_rejects_bad_window_and_duplicate_shop():
    payload=envelope().model_dump()
    payload["shops"]=["101","101","303"]
    with pytest.raises(ValidationError):Envelope.model_validate(payload)
    payload=envelope().model_dump()
    payload["end"]="2026-11-22"
    with pytest.raises(ValidationError):Envelope.model_validate(payload)


def test_timeout_never_checkpoints():
    calls=[]
    with httpx.Client(transport=transport(calls,"timeout")) as http:
        with pytest.raises(httpx.ReadTimeout):run(envelope(),http)
    assert [method for method,_ in calls]==["GET"]


def test_bad_evidence_never_checkpoints():
    calls=[]
    with httpx.Client(transport=transport(calls,"bad_number")) as http:
        with pytest.raises(ValueError,match="invalid evidence"):run(envelope(),http)
    assert len(calls)==3


def test_bad_model_and_unproven_links_fail_closed():
    calls=[]
    with httpx.Client(transport=transport(calls)) as http:
        with pytest.raises(ValidationError):run(envelope(),http,model=lambda _: [{"issue":"no evidence"}])
    assert len(calls)==3
    calls=[]
    with httpx.Client(transport=transport(calls)) as http:
        with pytest.raises(ValueError,match="model evidence link mismatch"):
            run(envelope(),http,model=lambda shop:[{"shop_id":shop.shop_id,"issue":"fixture","possible_cause":"fixture",
                                                  "action":"fixture","evidence_ids":["unknown"]}])
    assert len(calls)==3

@pytest.mark.parametrize("count", [1, 2])
def test_bounded_personal_scope_checkpoints_only_after_all_reads(count):
    payload = envelope().model_dump()
    payload["shops"] = payload["shops"][:count]
    calls = []

    def respond(request):
        calls.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json=tool(request.url.path.rsplit("/", 1)[-1], "normal"))
        assert [row["shop_id"] for row in json.loads(request.content)["shops"]] == payload["shops"]
        return httpx.Response(200, json={"checkpoint_id": str(uuid4())})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        run(Envelope.model_validate(payload), http)
    assert calls == ["GET"] * count + ["POST"]

@pytest.mark.parametrize("count", [1, 2, 3])
def test_stdio_checkpoint_requires_all_and_only_bound_shops(count):
    from io import BytesIO

    from .container_worker import execute

    task = envelope().model_dump(mode="json", exclude={"tool_base", "tool_token", "checkpoint_base", "checkpoint_token"})
    task["shops"] = task["shops"][:count]
    ckpt = str(uuid4())
    responses = [{"status": 200, "body": json.dumps(tool(shop, "normal"))} for shop in task["shops"]]
    responses.append({"status": 200, "body": json.dumps({"checkpoint_id": ckpt})})
    inputs = [{"kind": "task", "task": task}, *responses]
    reader = BytesIO("".join(json.dumps(frame) + "\n" for frame in inputs).encode())
    writer = BytesIO()

    execute(reader, writer)

    output = [json.loads(line) for line in writer.getvalue().splitlines()]
    assert [frame["kind"] for frame in output] == ["tool"] * count + ["checkpoint", "result"]
    assert [frame["shop"] for frame in output[:count]] == task["shops"]
    assert json.loads(output[-2]["body"]) == output[-1]["report"]
    assert output[-1]["checkpoint_id"] == ckpt


def test_isolated_linux_worker_delegates_bounded_question_frame(monkeypatch):
    from io import BytesIO
    from . import wp15_container_worker

    monkeypatch.setenv("MERCHANT_MODEL_MODE", "mock")
    task = envelope().model_dump(mode="json", exclude={"tool_base", "tool_token", "checkpoint_base", "checkpoint_token"})
    task["question"] = "分析最近七天门店流量"
    request = {"kind": "task", "task": task}
    mailbox = BytesIO((json.dumps(request) + "\n").encode())
    output = BytesIO()
    dispatch = []
    monkeypatch.setattr(wp15_container_worker, "execute_task_frame",
                        lambda frame, reader, writer: dispatch.append((frame, reader, writer)))
    wp15_container_worker.execute(mailbox,output)
    assert dispatch == [(request,mailbox,output)]

    request["task"]["shops"] = ["101", "202", "303", "404"]
    oversized = BytesIO((json.dumps(request) + "\n").encode())
    with pytest.raises(ValueError, match="exact six-shop"):
        wp15_container_worker.execute(oversized,output)
