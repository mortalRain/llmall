"""Loopback checkpoint writer and verifier. Only this service has checkpoint credentials."""
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import hmac
import os
import sys
import time
from typing import TypedDict
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, HTTPException, Request
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import START,END,StateGraph

from worker import LIMIT, Report
from marketing_contract import EXTENSION, decode
from marketing_projection import canonical
from financial_evidence_bundle import (
    KEY as FINANCIAL, build_extension as financial_extension, decode_extension as verify_financial
)


class Final(TypedDict):
    report_hash: str
    report: dict


def graph(saver):
    workflow=StateGraph(Final)
    workflow.add_node("persist_result",lambda _: {})
    workflow.add_edge(START,"persist_result")
    workflow.add_edge("persist_result",END)
    return workflow.compile(checkpointer=saver)


@asynccontextmanager
async def lifespan(app: FastAPI):
    for name in ("MERCHANT_CHECKPOINT_DSN","MERCHANT_CHECKPOINT_SIGN","MERCHANT_CHECKPOINT_VERIFY"):
        if not os.environ.get(name):
            raise RuntimeError(f"{name} required")
    yield


app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)


def verify_write(run: UUID, token: str, fixture_hash: str | None = None):
    timestamp, sep, provided=token.partition(".")
    if not sep or not timestamp.isdecimal() or len(timestamp)>12:
        raise HTTPException(403,"CHECKPOINT_SCOPE_INVALID")
    seconds=int(timestamp)
    now=int(time.time())
    binding=f"{run}:{seconds}"
    if fixture_hash is not None:
        if len(fixture_hash) != 64 or any(c not in "0123456789abcdef" for c in fixture_hash):
            raise HTTPException(403,"CHECKPOINT_SCOPE_INVALID")
        binding += f":merchant-marketing-evidence.v1:{fixture_hash}"
    expected=hmac.digest(os.environ["MERCHANT_CHECKPOINT_SIGN"].encode(),binding.encode(),"sha256").hex()
    if seconds<now or seconds>now+45 or not hmac.compare_digest(provided,expected):
        raise HTTPException(403,"CHECKPOINT_SCOPE_INVALID")


def connect():
    return psycopg.connect(os.environ["MERCHANT_CHECKPOINT_DSN"],autocommit=True,
                           row_factory=dict_row,prepare_threshold=0)


@app.post("/checkpoint/{run}")
async def save(run: UUID, request: Request):
    from starlette.concurrency import run_in_threadpool
    fixture_hash = request.headers.get("x-merchant-fixture-hash")
    verify_write(run,request.headers.get("x-checkpoint-permit",""), fixture_hash)
    chunks=bytearray()
    async for chunk in request.stream():
        chunks.extend(chunk)
        if len(chunks)>LIMIT:
            raise HTTPException(413,"CHECKPOINT_TOO_LARGE")
    try:
        model = Report
        if fixture_hash and os.environ.get("WP15_FINANCIAL_LIFECYCLE") == "wp15-isolated":
            from worker import SyntheticReport
            model = SyntheticReport
        parsed=model.model_validate_json(chunks,strict=False)
    except ValueError:
        raise HTTPException(422,"CHECKPOINT_BAD_REPORT")
    if parsed.run_id != run:
        raise HTTPException(403,"CHECKPOINT_RUN_MISMATCH")

    if fixture_hash and not os.environ.get("MERCHANT_MARKETING_FIXTURE_CONFIG"):
        raise HTTPException(403,"MARKETING_FIXTURE_DISABLED")

    def persist():
        with connect() as conn:
            if not conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,38))",(str(run),)).fetchone()["pg_try_advisory_lock"]:
                raise HTTPException(409,"CHECKPOINT_IN_PROGRESS")
            saver=PostgresSaver(conn)
            cfg={"configurable":{"thread_id":str(run)}}
            if saver.get_tuple(cfg) is not None:
                raise HTTPException(409,"CHECKPOINT_THREAD_USED")
            report = parsed.model_dump(mode="json", exclude_unset=True)
            wire = bytes(chunks)
            if fixture_hash:
                try:
                    settings = Path(os.environ["MERCHANT_MARKETING_FIXTURE_CONFIG"]).resolve(strict=True)
                    if json.loads(settings.read_bytes())["datasetHash"] != fixture_hash:
                        raise ValueError("MARKETING_DATASET_BINDING")
                    wp15 = None
                    if os.environ.get("WP15_FINANCIAL_LIFECYCLE") == "wp15-isolated":
                        wp15 = conn.execute("SELECT ops.wp15_report_bundle(%s) AS binding", (run,)).fetchone()["binding"]
                    if wp15 is not None:
                        if wp15["datasetHash"] != fixture_hash:
                            raise ValueError("FINANCIAL_OPERATING_DIGEST")
                        data = json.loads(Path(json.loads(settings.read_bytes())["dataset"]).read_bytes())
                        proof = financial_extension(report, wp15, data)
                        verify_financial(report, proof, wp15)
                        report[FINANCIAL] = proof
                    else:
                        run_projection = subprocess.run(
                            [sys.executable, "-X", "utf8", "-B", str(Path(__file__).with_name("marketing_projection.py")), str(settings)],
                            input=canonical(report), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
                            timeout=5, env={k:os.environ[k] for k in ("SystemRoot","WINDIR") if k in os.environ})
                        projection = json.loads(run_projection.stdout)
                        decode(report, projection, fixture_hash)
                        report[EXTENSION] = projection
                    wire = canonical(report)
                    if len(wire) > LIMIT:
                        raise ValueError("MARKETING_REPORT_TOO_LARGE")
                except (ValueError, OSError, EOFError, KeyError, TypeError, subprocess.SubprocessError) as error:
                    raise HTTPException(422,"MARKETING_EVIDENCE_UNVERIFIED") from error
            runner=graph(saver)
            runner.invoke({"report":report,"report_hash":sha256(wire).hexdigest()},cfg)
            state=runner.get_state(cfg)
            if state.next or "checkpoint_id" not in state.config["configurable"]:
                raise HTTPException(503,"CHECKPOINT_INCOMPLETE")
            receipt = {"checkpoint_id":state.config["configurable"]["checkpoint_id"]}
            if fixture_hash:
                receipt["report"] = wire.decode("utf-8")
            return receipt
    return await run_in_threadpool(persist)


@app.get("/checkpoint/{run}/{checkpoint_id}")
def read(run: UUID,checkpoint_id: UUID,request: Request):
    if not hmac.compare_digest(request.headers.get("x-checkpoint-verify",""),
                              os.environ["MERCHANT_CHECKPOINT_VERIFY"]):
        raise HTTPException(403,"CHECKPOINT_VERIFY_DENIED")
    _, receipt = verified_state(run, checkpoint_id)
    return {key:value for key,value in receipt.items() if key != "checkpoint_id"}


def verified_state(run: UUID, checkpoint_id: UUID):
    with connect() as conn:
        saver=PostgresSaver(conn)
        cfg={"configurable":{"thread_id":str(run),"checkpoint_id":str(checkpoint_id)}}
        if saver.get_tuple(cfg) is None:
            raise HTTPException(404,"CHECKPOINT_NOT_FOUND")
        state=graph(saver).get_state(cfg)
        value=state.values
        if state.next or "report" not in value:
            raise HTTPException(409,"CHECKPOINT_NOT_TERMINAL")
        report = value["report"]
        if report.get("run_id") != str(run):
            raise HTTPException(409,"CHECKPOINT_RUN_MISMATCH")
        if EXTENSION in report:
            base = {key:item for key,item in report.items() if key != EXTENSION}
            try:
                decode(base, report[EXTENSION], report[EXTENSION]["manifest"]["source"]["datasetHash"])
                if sha256(canonical(report)).hexdigest() != value["report_hash"]:
                    raise ValueError("CHECKPOINT_REPORT_HASH")
            except (ValueError, OSError, EOFError, KeyError, TypeError) as error:
                raise HTTPException(409,"MARKETING_CHECKPOINT_UNVERIFIED") from error
        if FINANCIAL in report:
            base = {key:item for key,item in report.items() if key != FINANCIAL}
            proof = report[FINANCIAL]
            try:
                binding = {key:proof[key] for key in ("taskId","runId","generationId","fence","shopIds",
                                                      "datasetHash","financialEvidenceBundleHash")}
                binding["financialEvidenceContract"] = proof["contractVersion"]
                verify_financial(base, proof, binding)
                if sha256(canonical(report)).hexdigest() != value["report_hash"]:
                    raise ValueError("CHECKPOINT_REPORT_HASH")
            except (ValueError, OSError, EOFError, KeyError, TypeError) as error:
                raise HTTPException(409,"FINANCIAL_CHECKPOINT_UNVERIFIED") from error
        return report, {"run_id":str(run),"report_hash":value["report_hash"],"task_id":report["task_id"],
                        "generation_id":report["generation_id"],"fence":report["fence"],
                        "checkpoint_id":str(checkpoint_id)}


@app.post("/marketing/{run}/{checkpoint_id}")
def prepare_marketing(run: UUID, checkpoint_id: UUID, request: Request):
    token = os.environ.get("MERCHANT_MARKETING_PLAN_TOKEN")
    if not token or not hmac.compare_digest(request.headers.get("x-marketing-plan",""), token):
        raise HTTPException(403,"MARKETING_PLAN_DENIED")
    report, receipt = verified_state(run, checkpoint_id)
    if receipt["report_hash"] != request.headers.get("x-published-report"):
        raise HTTPException(409,"MARKETING_PUBLICATION_BINDING")
    dataset = request.headers.get("x-marketing-dataset")
    if EXTENSION not in report or dataset != report[EXTENSION]["manifest"]["source"]["datasetHash"]:
        raise HTTPException(409,"MARKETING_DATASET_BINDING")
    receipt["dataset_hash"] = dataset
    try:
        settings = Path(os.environ["MERCHANT_MARKETING_FIXTURE_CONFIG"]).resolve(strict=True)
        prepared = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", str(Path(__file__).with_name("marketing_proposals.py")), str(settings)],
            input=canonical([report, receipt]), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
            timeout=10, env={k:os.environ[k] for k in ("SystemRoot","WINDIR") if k in os.environ})
        if len(prepared.stdout) > 1048576:
            raise ValueError("MARKETING_PLAN_TOO_LARGE")
        return json.loads(prepared.stdout)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        raise HTTPException(422,"MARKETING_PLAN_UNVERIFIED") from error


@app.post("/campaign-evaluation")
async def campaign_evaluation(request: Request):
    from starlette.concurrency import run_in_threadpool
    from campaign_evaluation import CampaignObservations, evaluate_campaign

    token = os.environ.get("MERCHANT_MARKETING_PLAN_TOKEN")
    if (os.environ.get("MERCHANT_NEXT56_ISOLATED_CAMPAIGN") != "true" or not token
            or not hmac.compare_digest(request.headers.get("x-marketing-plan", ""), token)):
        raise HTTPException(403, "CAMPAIGN_EVALUATION_DENIED")
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > 8192:
            raise HTTPException(413, "CAMPAIGN_OBSERVATION_TOO_LARGE")
    try:
        observations = CampaignObservations.model_validate_json(data)
    except ValueError as error:
        raise HTTPException(422, "CAMPAIGN_OBSERVATION_INVALID") from error
    return await run_in_threadpool(evaluate_campaign, observations)


@app.post("/copilot")
async def copilot(request: Request):
    from starlette.concurrency import run_in_threadpool
    from merchant_copilot import Copilot, CopilotError
    from copilot_live import Mailbox

    token = os.environ.get("MERCHANT_MARKETING_PLAN_TOKEN")
    if (os.environ.get("MERCHANT_NEXT56_ISOLATED_CAMPAIGN") != "true"
            or os.environ.get("MERCHANT_COPILOT_ENABLED") != "true" or not token
            or not hmac.compare_digest(request.headers.get("x-marketing-plan", ""), token)):
        raise HTTPException(403, "COPILOT_DENIED")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 4 * 1024 * 1024:
            raise HTTPException(413, "COPILOT_INPUT_TOO_LARGE")
        data.extend(chunk)
    try:
        query = json.loads(data)
    except (ValueError, RecursionError) as error:
        raise HTTPException(422, "COPILOT_INPUT") from error
    actor = query.get("actor") if isinstance(query, dict) else None
    if not isinstance(actor, str) or not actor or len(actor) > 128 or "\x00" in actor:
        raise HTTPException(422, "ACTOR_INVALID")

    def execute():
        # Share one transaction across the conversation checkpoint and its workflow receipt.
        # Java performs external operations between TURN and UPDATE using the message identity.
        try:
            with connect() as conn, conn.transaction():
                if query.get("op") in ("GET", "LIST"):
                    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                else:
                    locked = conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 57)) AS acquired",
                                          (actor,)).fetchone()["acquired"]
                    if not locked:
                        raise HTTPException(409, "COPILOT_IN_PROGRESS")
                mode = os.environ.get("MERCHANT_COPILOT_DEVELOPMENT_MODEL")
                live = Mailbox("/live-model", live_analysis=mode == "mailbox") if mode in {"mailbox", "mailbox-three"} else None
                return Copilot(PostgresSaver(conn), live).handle(query)
        except CopilotError as error:
            raise HTTPException(error.status, str(error)) from error

    return await run_in_threadpool(execute)


@app.post("/strategy-preview/{run}/{checkpoint_id}")
async def strategy_preview(run: UUID, checkpoint_id: UUID, request: Request):
    return await published_assessment(run, checkpoint_id, request, action_plan=False)


@app.post("/action-plans/{run}/{checkpoint_id}")
async def action_plans(run: UUID, checkpoint_id: UUID, request: Request):
    return await published_assessment(run, checkpoint_id, request, action_plan=True)


@app.post("/discount-research/{run}/{checkpoint_id}")
async def discount_research(run: UUID, checkpoint_id: UUID, request: Request):
    return await published_assessment(run, checkpoint_id, request, action_plan=False, discount=True)


@app.post("/discount-strategy/{run}/{checkpoint_id}")
async def discount_strategy(run: UUID, checkpoint_id: UUID, request: Request):
    return await published_assessment(run, checkpoint_id, request, action_plan=False, discount=True, design=True)


@app.post("/discount-shadow/{run}/{checkpoint_id}")
async def discount_shadow(run: UUID, checkpoint_id: UUID, request: Request):
    return await published_assessment(run, checkpoint_id, request, action_plan=False, shadow=True)


async def published_assessment(run, checkpoint_id, request, *, action_plan, discount=False, design=False, shadow=False):
    from starlette.concurrency import run_in_threadpool

    token = os.environ.get("MERCHANT_MARKETING_PLAN_TOKEN")
    if not token or not hmac.compare_digest(request.headers.get("x-marketing-plan", ""), token):
        raise HTTPException(403, "MARKETING_PLAN_DENIED")
    chunks = bytearray()
    async for chunk in request.stream():
        chunks.extend(chunk)
        if len(chunks)>32_768:
            raise HTTPException(413, "STRATEGY_PREVIEW_TOO_LARGE")
    try:
        query = json.loads(chunks)
        shop = query["shopId"]
        reviews = query["reviews"]
        expected = {"shopId", "reviews", "historySignal"} if action_plan else {"shopId", "reviews"}
        history_signal = query.get("historySignal") if action_plan else None
        if type(query) is not dict or set(query)!=expected or (
                type(shop) is not str or not shop.isdecimal() or type(reviews) is not list or len(reviews)>6):
            raise ValueError("INVALID_PREVIEW_INPUT")
        if history_signal is not None and (type(history_signal) is not str or
                not 1 <= len(history_signal) <= 80 or len(reviews) != 1):
            raise ValueError("INVALID_HISTORY_INPUT")
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(422, "STRATEGY_PREVIEW_INPUT_INVALID") from error

    def verify_and_preview():
        report, receipt = verified_state(run, checkpoint_id)
        dataset = request.headers.get("x-marketing-dataset")
        if (receipt["report_hash"] != request.headers.get("x-published-report") or EXTENSION not in report
                or report[EXTENSION]["manifest"]["source"]["datasetHash"] != dataset):
            raise HTTPException(409, "STRATEGY_PREVIEW_PUBLICATION_BINDING")
        receipt["dataset_hash"] = dataset
        try:
            profile = [report, receipt, shop, reviews]
            script = ("discount_guardrail_shadow.py" if shadow else
                      "discount_cost_control_strategy.py" if design else
                      "discount_cost_assessment.py" if discount else
                      "merchant_action_plan.py" if action_plan else "strategy_fit_preview.py")
            command = [sys.executable, "-X", "utf8", "-B", str(Path(__file__).with_name(script))]
            if action_plan:
                profile.append(history_signal)
            elif not discount:
                command.append(str(Path(os.environ["MERCHANT_MARKETING_FIXTURE_CONFIG"]).resolve(strict=True)))
            result = subprocess.run(
                command, input=canonical(profile), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                check=True, timeout=5, env={k: os.environ[k] for k in ("SystemRoot","WINDIR") if k in os.environ})
            if len(result.stdout)>65_536:
                raise ValueError("STRATEGY_PREVIEW_RESPONSE_TOO_LARGE")
            return json.loads(result.stdout)
        except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
            raise HTTPException(422, "STRATEGY_PREVIEW_UNVERIFIED") from error
    return await run_in_threadpool(verify_and_preview)


if __name__=="__main__":
    import uvicorn
    uvicorn.run(app,host="127.0.0.1",port=int(sys.argv[1]),access_log=False)
