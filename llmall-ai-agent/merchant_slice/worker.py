"""One permit-bound analytics worker. All business data arrives through Java."""
from datetime import date, timedelta
import json
import sys
from typing import Annotated, Literal, TypedDict
from uuid import UUID

import httpx
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

LIMIT = 262_144
USER_ID = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,18}$")]
BASE = Annotated[str, StringConstraints(pattern=r"^http://127\.0\.0\.1:[1-9][0-9]{0,4}$")]


class Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: UUID
    run_id: UUID
    generation_id: UUID
    fence: int = Field(gt=0)
    shops: list[USER_ID] = Field(min_length=1, max_length=3)
    start: date
    end: date
    tool_base: BASE
    tool_token: str = Field(min_length=32,max_length=256)
    checkpoint_base: BASE
    checkpoint_token: str = Field(min_length=32,max_length=256)
    question: Annotated[str,StringConstraints(min_length=1,max_length=400)] | None = None

    @model_validator(mode="after")
    def bounded(self):
        if len(set(self.shops)) != len(self.shops) or (self.end-self.start).days != 7:
            raise ValueError("One to three distinct shops and seven dates required")
        return self


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-f0-9]{64}$")
    shop_id: USER_ID
    source: str = Field(min_length=1, max_length=120)
    metric: str = Field(min_length=1,max_length=100)
    status: Literal["AVAILABLE","PARTIAL","UNAVAILABLE"]
    value: int | None
    unit: Literal["COUNT","CNY_FEN","TEXT"]
    note: str = Field(max_length=280)


class ToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shop_id: USER_ID
    shop_name: str = Field(min_length=1,max_length=150)
    start: date
    end: date
    items: list[Evidence] = Field(min_length=1, max_length=80)


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shop_id: USER_ID
    issue: str = Field(max_length=200)
    possible_cause: str = Field(max_length=240)
    action: str = Field(max_length=260)
    evidence_ids: list[str] = Field(min_length=1,max_length=10)
    comparison_shop_id: USER_ID | None = None
    kind: Annotated[str,StringConstraints(pattern=r"^[A-Z_]{1,40}$")] | None = None


class AnalysisIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    focus: list[str] = Field(min_length=1,max_length=4)
    window: Literal["PREVIOUS_SEVEN_DAYS"]
    store_count: Literal[1, 2, 3]


class AnalysisPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    focus: list[str] = Field(min_length=1,max_length=4)
    domains: list[Literal["SHOP","TRADE","PROMOTION","CONTENT"]] = Field(min_length=1,max_length=4)
    summary: list[str] = Field(min_length=1,max_length=4)
    tool_calls: Literal[1, 2, 3]


class ModelUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: Literal["mock-merchant-v1","deepseek-flash"]
    requests: Literal[2]
    input_tokens: int = Field(ge=1,le=24_000)
    output_tokens: int = Field(ge=1,le=2400)
    elapsed_ms: int = Field(ge=0)
    failures: Literal[0]
    estimated_usd: str = Field(pattern=r"^(UNKNOWN_COST|0\.[0-9]{6})$")
    source: Literal["MOCK_ESTIMATE","PROVIDER_USAGE"]


class CoverageWarning(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shop_id: USER_ID
    metric: Annotated[str,StringConstraints(min_length=1,max_length=100)]
    status: Literal["PARTIAL","UNAVAILABLE"]
    evidence_id: Annotated[str,StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class Report(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: UUID
    run_id: UUID
    generation_id: UUID
    fence: int
    start: date
    end: date
    shops: list[ToolResult] = Field(min_length=1,max_length=3)
    findings: list[Finding] = Field(max_length=24)
    limitations: list[str] = Field(max_length=10)
    coverage_warnings: list[CoverageWarning] = Field(default_factory=list,max_length=48)
    question: Annotated[str,StringConstraints(min_length=1,max_length=400)] | None = None
    intent: AnalysisIntent | None = None
    plan: AnalysisPlan | None = None
    model_usage: ModelUsage | None = None

    @model_validator(mode="after")
    def full_analysis(self):
        if any(value is not None for value in (self.question,self.intent,self.plan,self.model_usage)):
            if None in (self.question,self.intent,self.plan,self.model_usage) or self.intent.focus!=self.plan.focus:
                raise ValueError("analysis metadata must be complete")
            if self.intent.store_count != len(self.shops) or self.plan.tool_calls != len(self.shops):
                raise ValueError("analysis scope does not match the report")
        return self


class SyntheticReport(Report):
    """WP15 fixture shape. The legacy model remains capped at three shops."""
    shops: list[ToolResult] = Field(min_length=6,max_length=6)


class State(TypedDict, total=False):
    shops: list[dict]
    findings: list[dict]
    report: dict
    saved_checkpoint: str


def reason(shop: ToolResult) -> list[Finding]:
    out = []
    by_name = {item.metric: item for item in shop.items}
    traffic = by_name.get("pv_7d")
    paid = by_name.get("trade_paid_orders")
    claimed = by_name.get("coupon_claimed")
    used = by_name.get("coupon_used")
    if traffic and paid and traffic.status == paid.status == "AVAILABLE" and traffic.value and paid.value is not None:
        issue = "有访问但没有确认支付" if paid.value == 0 else "建议检查访问与支付转化"
        out.append(Finding(shop_id=shop.shop_id, issue=issue,
            possible_cause="流量与订单分属不同来源，无法据此确定归因。",
            action="按日期核对商品页、营业时段和订单确认记录，优先排查访问高而下单少的时段。",
            evidence_ids=[traffic.id,paid.id]))
    if claimed and used and claimed.status == used.status == "AVAILABLE" and claimed.value and used.value is not None:
        out.append(Finding(shop_id=shop.shop_id, issue="复核领券后使用情况",
            possible_cause="领取与使用分别按事件日期统计，可能涉及不同批次。",
            action="按券批次检查有效期、适用规则和顾客使用入口。",
            evidence_ids=[claimed.id,used.id]))
    first=by_name.get("pv_"+shop.start.isoformat())
    last=by_name.get("pv_"+(shop.end-timedelta(days=1)).isoformat())
    if first and last and first.status == last.status == "AVAILABLE" and first.value is not None and last.value is not None:
        movement="上升" if last.value>first.value else "下降" if last.value<first.value else "持平"
        out.append(Finding(shop_id=shop.shop_id,issue="首尾两日留存 PV "+movement,
            possible_cause="仅比较两个自然日报，不能区分营业时段、星期和活动的影响。",
            action="继续按同一星期与统计口径复核其他日期，避免将单日波动当作长期趋势。",
            evidence_ids=[first.id,last.id]))
    missing = [item.id for item in shop.items if item.status != "AVAILABLE"]
    if missing:
        out.append(Finding(shop_id=shop.shop_id, issue="部分经营数据缺失或口径不完整",
            possible_cause="数据源未提供完整留存、可用指标或覆盖依据。",
            action="先检查数据采集与统计口径，再比较门店或评估经营变化。",evidence_ids=missing[:10]))
    return out


def run(envelope: Envelope, http: httpx.Client, model=reason, *, report_type=Report) -> dict:
    """Run a bounded graph. Checkpoint transport carries no database credential."""
    reports: list[ToolResult] = []

    def authorize(_state):
        return {}

    def load_context(_state):
        return {}

    def plan(_state):
        return {}

    def execute_tools(_state):
        for shop in envelope.shops:
            response = http.get(f"{envelope.tool_base}/internal/merchant-agent/tools/{shop}",
                                headers={"X-Merchant-Permit":envelope.tool_token})
            response.raise_for_status()
            if len(response.content)>LIMIT:
                raise ValueError("tool body limit")
            item=ToolResult.model_validate_json(response.content)
            if (item.shop_id,item.start,item.end)!=(shop,envelope.start,envelope.end):
                raise ValueError("tool binding mismatch")
            reports.append(item)
        return {"shops":[r.model_dump(mode="json") for r in reports]}

    def verify_evidence(_state):
        ids=set()
        for shop in reports:
            for item in shop.items:
                if (item.shop_id != shop.shop_id or item.id in ids
                    or item.status=="UNAVAILABLE" and item.value is not None
                    or item.status!="UNAVAILABLE" and item.value is None and item.unit!="TEXT"
                    or item.value is not None and item.value<0):
                    raise ValueError("invalid evidence")
                ids.add(item.id)
        return {}

    def analyze(_state):
        findings = [Finding.model_validate(f.model_dump(exclude_unset=True) if isinstance(f,Finding) else f)
                    for shop in reports for f in model(shop)]
        allowed = {shop.shop_id:{item.id for item in shop.items} for shop in reports}
        if any(not set(f.evidence_ids)<=allowed.get(f.shop_id,set()) for f in findings):
            raise ValueError("model evidence link mismatch")
        return {"findings":[finding.model_dump(exclude_unset=True) for finding in findings]}

    def generate(state):
        report = report_type(task_id=envelope.task_id,run_id=envelope.run_id,generation_id=envelope.generation_id,
            fence=envelope.fence,start=envelope.start,end=envelope.end,shops=reports,findings=state["findings"],
            limitations=["七天为上海时区完整自然日。", "不同业务库按各自观测时间统计，数据不具有跨库原子快照。",
                         "缺失数据保持未知。交易确认金额按分，非净收入。", "本报告不执行营销、资金或券操作。"])
        return {"report":report.model_dump(mode="json",exclude_unset=True)}

    def persist(state):
        body=json.dumps(state["report"],ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()
        if len(body)>LIMIT:
            raise ValueError("report body limit")
        response=http.post(f"{envelope.checkpoint_base}/checkpoint/{envelope.run_id}",
                           headers={"X-Checkpoint-Permit":envelope.checkpoint_token},content=body)
        response.raise_for_status()
        return {"saved_checkpoint":response.json()["checkpoint_id"]}

    graph=StateGraph(State)
    nodes = (("authorize",authorize),("load_context",load_context),("plan",plan),("execute_tools",execute_tools),
             ("verify_evidence",verify_evidence),("analyze",analyze),("generate_report",generate),
             ("persist_result",persist),("completed",lambda _:{}))
    previous=START
    for name,node in nodes:
        graph.add_node(name,node)
        graph.add_edge(previous,name)
        previous=name
    graph.add_edge(previous,END)
    return graph.compile().invoke({},config={"recursion_limit":12})


def main():
    payload=sys.stdin.buffer.readline(32769)
    if len(payload)>32768:
        raise ValueError("envelope too large")
    envelope=Envelope.model_validate_json(payload)
    with httpx.Client(timeout=httpx.Timeout(1.0,read=2.2),follow_redirects=False,trust_env=False) as client:
        if envelope.question is None:
            result=run(envelope,client)
        else:
            if __package__:
                from .model_provider import ModelFailure, provider_for
                from .reasoning import run_reasoning
            else:
                from model_provider import ModelFailure, provider_for
                from reasoning import run_reasoning
            provider=None
            try:
                provider=provider_for(envelope)
                result=run_reasoning(envelope,client,provider)
            except ModelFailure as failure:
                usage=provider.usage.snapshot() if provider is not None else {}
                sys.stdout.buffer.write(json.dumps({"failure":failure.code,"usage":usage}).encode("ascii")+b"\n")
                return
    wire=json.dumps({"report":result["report"],"checkpoint_id":result["saved_checkpoint"]},ensure_ascii=False,
                    sort_keys=True,separators=(",",":")).encode("utf-8")
    sys.stdout.buffer.write(wire+b"\n")


if __name__=="__main__":
    try:
        main()
    except (ValueError,TypeError,KeyError,httpx.HTTPError):
        print("merchant_worker_failed",file=sys.stderr)
        sys.exit(2)
