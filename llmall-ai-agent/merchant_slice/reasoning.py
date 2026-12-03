"""Merchant reasoning over bounded intent and a read-only evidence projection."""
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
import json
from typing import Literal

import httpx
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field, ValidationError

if __package__:
    from .model_provider import LiveProvider, ModelFailure, canonical, parse_object
    from .question_scope import question_scope
    from .worker import LIMIT, Report, ToolResult
else:
    from model_provider import LiveProvider, ModelFailure, canonical, parse_object
    from question_scope import question_scope
    from worker import LIMIT, Report, ToolResult

FOCUS = {
    "OVERVIEW": ("流量、订单、优惠券与评价", ("SHOP","TRADE","PROMOTION","CONTENT")),
    "TRAFFIC_PAYMENT": ("流量与交易确认支付", ("SHOP","TRADE")),
    "COUPONS": ("优惠券领取与使用", ("PROMOTION",)),
    "FEEDBACK": ("评价反馈", ("CONTENT",)),
    "STORE_COMPARISON": ("门店横向比较", ("SHOP","TRADE","PROMOTION","CONTENT")),
}
METRICS = {
    "SHOP": {"pv_7d","uv_daily_sum","uv_period"},
    "TRADE": {"orders_created","trade_paid_orders","trade_confirmed_cents","verified_vouchers","exact_paid_orders"},
    "PROMOTION": {"coupon_claimed","coupon_used","active_coupon_types"},
    "CONTENT": {"review_count","review_samples"},
    "SEARCH": {"unavailable_search"},
}
LABELS={"等候","服务","价格","其他反馈"}
REQUIRED_METRICS=set().union(*METRICS.values())

class Strict(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True,hide_input_in_errors=True)


class Intent(Strict):
    window: Literal["PREVIOUS_SEVEN_DAYS","UNSUPPORTED"]
    focus: list[Literal["OVERVIEW","TRAFFIC_PAYMENT","COUPONS","FEEDBACK","STORE_COMPARISON"]] = Field(min_length=1,max_length=4)
    stores: list[Literal["S1","S2","S3"]] = Field(min_length=1,max_length=3)
    clarification: Literal["WINDOW","SCOPE"] | None


class Draft(Strict):
    kind: str = Field(max_length=40)
    store: Literal["S1","S2","S3"]
    peer: Literal["S1","S2","S3"] | None
    evidence: list[str] = Field(min_length=1,max_length=4)
    hypothesis: str = Field(max_length=40)
    action: str = Field(max_length=40)


class Findings(Strict):
    findings: list[Draft] = Field(max_length=12)


@dataclass(frozen=True)
class Rule:
    scope: str
    metrics: tuple
    title: str
    hypothesis: str
    action: str


RULES = {
    "LOW_ORDERS_PER_VIEW": Rule("TRAFFIC_PAYMENT",("pv_7d","trade_paid_orders"),"有一定流量，支付确认订单相对少","FUNNEL","CHECK_FUNNEL"),
    "HIGH_ORDERS_PER_VIEW": Rule("TRAFFIC_PAYMENT",("pv_7d","trade_paid_orders"),"访问量较低，确认订单相对集中","AUDIENCE","CHECK_OPERATING_HOURS"),
    "COUPON_GAP": Rule("COUPONS",("coupon_claimed","coupon_used"),"同期领券明显多于用券","COUPON_TERMS","REVIEW_COUPON_BATCH"),
    "PV_MOVEMENT": Rule("TRAFFIC_PAYMENT",("start_pv","last_pv"),"首尾两日访问量存在变化","CALENDAR","CHECK_OPERATING_HOURS"),
    "PEER_PAYMENT_GAP": Rule("STORE_COMPARISON",("trade_paid_orders","trade_paid_orders"),"两家门店的同期交易确认订单存在差异","STORE_MIX","COMPARE_MATCHED_DAYS"),
    "PEER_AMOUNT_GAP": Rule("STORE_COMPARISON",("trade_confirmed_cents","trade_confirmed_cents"),"两家门店的同期确认金额存在明显差异","STORE_MIX","REVIEW_ORDER_AMOUNTS"),
    "AMOUNT_WITHOUT_ORDERS": Rule("TRAFFIC_PAYMENT",("trade_paid_orders","trade_confirmed_cents"),"确认金额与订单计数存在口径异常","SAMPLE_SCOPE","REVIEW_ORDER_AMOUNTS"),
    "REVIEW_SIGNAL": Rule("FEEDBACK",("review_samples",),"评价样本可以作为复核线索","SAMPLE_SCOPE","REVIEW_FEEDBACK_SAMPLE"),
}
CAUSES = {
    "FUNNEL":"商品展示、流量来源或确认时间错位均可作为核查方向。",
    "AUDIENCE":"访问构成可能不同，同期访问与订单不能视为同一批用户。",
    "COUPON_TERMS":"可能与适用规则和可用期限有关。领取与使用统计可能来自不同批次。",
    "CALENDAR":"可能受星期、营业时段或留存口径影响。",
    "STORE_MIX":"店型、营业时段或客户构成可能不同。",
    "SAMPLE_SCOPE":"可能与样本或统计口径有关，当前证据不足以归因。",
    "DATA_COVERAGE":"数据覆盖不足，无法确定实际值。",
}
ACTIONS = {
    "CHECK_FUNNEL":"对齐同日访问、商品页和订单确认明细，查找优先复核的时间段。",
    "CHECK_OPERATING_HOURS":"对齐营业时段和同星期的留存日报，重复核对变化。",
    "REVIEW_COUPON_BATCH":"按门店及券批次复核有效期、入口与适用规则。",
    "COMPARE_MATCHED_DAYS":"先对齐门店的营业时段和数据口径，再比较同期差异。",
    "REVIEW_ORDER_AMOUNTS":"复核相关门店订单金额与确认口径，核验异常是否来自记录范围。",
    "REVIEW_FEEDBACK_SAMPLE":"检查固定分类反馈覆盖并由运营人员复核样本代表性。",
    "VERIFY_COLLECTION":"确认缺失来源、采集时段和指标统计口径，补齐后复核。",
}
PEER_RULES={"PEER_PAYMENT_GAP","PEER_AMOUNT_GAP"}
ALTERNATIVES={
    "LOW_ORDERS_PER_VIEW": (("AUDIENCE",),("CHECK_OPERATING_HOURS",)),
    "COUPON_GAP": (("SAMPLE_SCOPE",),("VERIFY_COLLECTION",)),
    "PEER_PAYMENT_GAP": (("SAMPLE_SCOPE",),("CHECK_OPERATING_HOURS",)),
    "REVIEW_SIGNAL": (("DATA_COVERAGE",),("VERIFY_COLLECTION",)),
}


def choices(kind, rule):
    other_hypotheses,other_actions=ALTERNATIVES.get(kind,((),()))
    return (rule.hypothesis,*other_hypotheses),(rule.action,*other_actions)


def contextual_metric(metric, envelope):
    if metric=="pv_"+envelope.start.isoformat():
        return "start_pv"
    if metric=="pv_"+(envelope.end-timedelta(days=1)).isoformat():
        return "last_pv"
    return metric


def java_evidence_id(start, end, row):
    # MerchantDomainRead hashes these fields in insertion order with Jackson UTF-8.
    ordered = {name: row[name] for name in ("source","metric","shop_id","status","unit","note","value")}
    serialized=json.dumps([str(start),str(end),ordered],ensure_ascii=False,separators=(",",":")).encode()
    return sha256(serialized).hexdigest()


def _evidence_valid(row, envelope, shop, seen_ids, seen_metrics):
    name=row.metric
    source=next((domain for domain, metrics in METRICS.items() if name in metrics),None)
    if source is None and any(name.startswith(prefix) for prefix in ("pv_","uv_")):
        source="SHOP" if name in {
            prefix+(envelope.start+timedelta(days=n)).isoformat()
            for n in range(7) for prefix in ("pv_","uv_")
        } else None
    unit="CNY_FEN" if name=="trade_confirmed_cents" else "TEXT" if name=="review_samples" else "COUNT"
    if (source is None or row.source!=f"llmall-{source.lower()}-service" or row.shop_id!=shop
        or row.id in seen_ids or name in seen_metrics or row.unit!=unit
        or row.id!=java_evidence_id(envelope.start,envelope.end,row.model_dump())):
        return False
    if name in {"uv_period","exact_paid_orders","unavailable_search"} and row.status!="UNAVAILABLE":
        return False
    if row.status=="UNAVAILABLE":
        return row.value is None
    if unit=="TEXT":
        labels=row.note.split("、")
        return row.status=="AVAILABLE" and row.value is None and 1<=len(labels)<=10 and set(labels)<=LABELS
    return row.value is not None and 0<=row.value<=2**63-1


def _plan_contract(intent, stores, scope):
    if (intent.window!="PREVIOUS_SEVEN_DAYS" or intent.clarification or intent.stores!=stores
        or len(set(intent.focus))!=len(intent.focus) or ("OVERVIEW" in intent.focus and len(intent.focus)!=1)
        or (scope.topics and tuple(intent.focus)!=scope.topics)):
        raise ModelFailure("SCOPE_UNSUPPORTED")


def _relation(kind, selected):
    if any(row["status"]!="AVAILABLE" for row in selected):
        return False
    values=[row["value"] for row in selected]
    if kind=="REVIEW_SIGNAL":
        return not {"服务","其他反馈"}.issuperset(selected[0].get("topics",()))
    a,b=values
    return {
        "LOW_ORDERS_PER_VIEW": lambda: a>=100 and 100*b<=3*a,
        "HIGH_ORDERS_PER_VIEW": lambda: 0<a<=120 and 100*b>=10*a,
        "COUPON_GAP": lambda: a>=20 and 4*b<=a,
        "PV_MOVEMENT": lambda: a!=b,
        "PEER_PAYMENT_GAP": lambda: max(a,b)>=10 and 2*min(a,b)<=max(a,b) and a!=b,
        "PEER_AMOUNT_GAP": lambda: max(a,b)>=10_000 and 3*min(a,b)<=max(a,b) and a!=b,
        "AMOUNT_WITHOUT_ORDERS": lambda: (a==0 and b>0) or (a>0 and b==0),
    }[kind]()


def _allowed(kind, focus, scope):
    if kind in PEER_RULES and scope.topics and "TRAFFIC_PAYMENT" not in focus:
        if any(topic in focus for topic in ("COUPONS","FEEDBACK")):
            return False
    return not scope.coverage_only and ("OVERVIEW" in focus or RULES[kind].scope in focus)


def _priority(kind, focus):
    topic=RULES[kind].scope
    order=focus.index(topic) if topic in focus else 0
    return order, kind!="AMOUNT_WITHOUT_ORDERS"


def mock_findings(payload):
    """Deterministic Mock response fixture. These suggestions do not bypass validation."""
    rows=payload["verified_observations"]
    focus=payload["validated_intent"]["focus"]
    stores=payload["authorized_store_aliases"]
    grouped={(row["store"],row["metric"]):row for row in rows}
    found=[]
    def propose(kind, store, peer, selected):
        rule=RULES[kind]
        if not selected or not all(selected) or not _relation(kind,selected):
            return
        found.append(dict(kind=kind,store=store,peer=peer,evidence=[r["ref"] for r in selected],
                          hypothesis=rule.hypothesis,action=rule.action))
    for kind,rule in RULES.items():
        if kind not in payload["allowed_finding_contracts"]:
            continue
        for i,store in enumerate(stores):
            if kind in PEER_RULES:
                for peer in stores[i+1:]:
                    propose(kind,store,peer,[grouped.get((shop,name)) for shop,name in zip((store,peer),rule.metrics)])
            else:
                propose(kind,store,None,[grouped.get((store,name)) for name in rule.metrics])
    return sorted(found,key=lambda item:_priority(item["kind"],focus))[:12]


def _validated(drafts, projection, shop_aliases, focus, scope):
    refs={row["ref"]:row for row in projection}
    seen=set()
    result=[]
    for candidate in drafts.findings:
        kind=candidate.kind
        rule=RULES.get(kind)
        if not rule or not _allowed(kind,focus,scope):
            raise ModelFailure("FINDINGS_INVALID")
        owners=tuple(sorted((candidate.store,candidate.peer))) if candidate.peer else (candidate.store,)
        code=(kind,owners)
        keys=candidate.evidence
        if (code in seen or len(set(keys))!=len(keys) or not set(keys)<=refs.keys()
            or candidate.hypothesis not in choices(kind,rule)[0] or candidate.action not in choices(kind,rule)[1]):
            raise ModelFailure("FINDINGS_INVALID")
        rows=[refs[key] for key in keys]
        if kind in PEER_RULES:
            valid_scope=(candidate.peer and candidate.peer!=candidate.store and len(rows)==2
                         and [r["store"] for r in rows]==[candidate.store,candidate.peer])
        else:
            valid_scope=candidate.peer is None and all(row["store"]==candidate.store for row in rows)
        if (not valid_scope or (rule.metrics and tuple(r["metric"] for r in rows)!=rule.metrics)
            or not _relation(kind,rows)):
            raise ModelFailure("FINDINGS_INVALID")
        seen.add(code)
        entry={"shop_id":shop_aliases[candidate.store],"kind":kind,"issue":rule.title,"possible_cause":CAUSES[candidate.hypothesis],
               "action":ACTIONS[candidate.action],"evidence_ids":[r["id"] for r in rows]}
        if candidate.peer:
            entry["comparison_shop_id"]=shop_aliases[candidate.peer]
        result.append(entry)
    return sorted(result,key=lambda item:_priority(item["kind"],focus))


def _json_response(http,method,url,limit,**kwargs):
    with http.stream(method,url,**kwargs) as response:
        response.raise_for_status()
        raw=bytearray()
        for chunk in response.iter_bytes():
            raw.extend(chunk)
            if len(raw)>limit:
                raise ModelFailure("EVIDENCE_INVALID")
    return bytes(raw)


def run_reasoning(envelope, http: httpx.Client, provider):
    shop_aliases={f"S{i}":shop for i,shop in enumerate(envelope.shops,1)}
    stores=list(shop_aliases)
    question=envelope.question
    scope=question_scope(question)

    def understand(_state):
        if scope.denied or scope.unsupported_window:
            raise ModelFailure("SCOPE_UNSUPPORTED")
        try:
            proposed=Intent.model_validate(provider.complete("plan",{"question":question,"stores":stores,
                "window":"PREVIOUS_SEVEN_DAYS","focus_options":list(FOCUS)}))
        except ValidationError:
            raise ModelFailure("INTENT_INVALID") from None
        return {"intent":proposed}

    def validate_scope(state):
        _plan_contract(state["intent"],stores,scope)
        return {}

    def plan_analysis(state):
        focus=state["intent"].focus
        domains=list(dict.fromkeys(domain for key in focus for domain in FOCUS[key][1]))
        plan={"focus":focus,"domains":domains,"tool_calls":len(stores),
              "summary":[FOCUS[key][0] for key in focus]}
        if isinstance(provider,LiveProvider):
            provider.bind_plan(state["intent"].model_dump(mode="json"),plan)
        return {"plan":plan}

    def collect(_state):
        try:
            raw=[_json_response(http,"GET",f"{envelope.tool_base}/internal/merchant-agent/tools/{shop}",LIMIT,
                        headers={"X-Merchant-Permit":envelope.tool_token}) for shop in shop_aliases.values()]
            return {"shops":[ToolResult.model_validate(parse_object(body)) for body in raw]}
        except ValidationError:
            raise ModelFailure("EVIDENCE_INVALID") from None
        except httpx.HTTPError:
            raise ModelFailure("EVIDENCE_TOOL_UNKNOWN") from None

    def verify(state):
        ids=set()
        projection=[]
        coverage=[]
        domains=state["plan"]["domains"]
        for (alias,shop),result in zip(shop_aliases.items(),state["shops"],strict=True):
            if (result.shop_id,result.start,result.end)!=(shop,envelope.start,envelope.end):
                raise ModelFailure("EVIDENCE_INVALID")
            metrics=set()
            for row in result.items:
                if not _evidence_valid(row,envelope,shop,ids,metrics):
                    raise ModelFailure("EVIDENCE_INVALID")
                ids.add(row.id)
                metrics.add(row.metric)
                domain=row.source.removeprefix("llmall-").removesuffix("-service").upper()
                name=contextual_metric(row.metric,envelope)
                relevant=(row.metric in scope.coverage_metrics if scope.coverage_metrics else
                          domain in domains and (row.metric in METRICS[domain] or name in {"start_pv","last_pv"}))
                if not relevant:
                    continue
                if row.status!="AVAILABLE":
                    coverage.append({"shop_id":shop,"metric":row.metric,"status":row.status,"evidence_id":row.id})
                obs={"ref":f"E{len(projection)+1:03}","id":row.id,"store":alias,"metric":name,
                     "status":row.status,"value":row.value,"unit":row.unit}
                if row.metric=="review_samples" and row.status=="AVAILABLE":
                    obs["topics"]=row.note.split("、")
                projection.append(obs)
            if not REQUIRED_METRICS<=metrics:
                raise ModelFailure("EVIDENCE_INVALID")
        return {"projection":projection,"coverage":coverage}

    def analyze(state):
        focus=state["intent"].focus
        options={key:{"metrics":r.metrics,"hypothesis":choices(key,r)[0],"action":choices(key,r)[1],"meaning":r.title}
                 for key,r in RULES.items() if _allowed(key,focus,scope)}
        try:
            raw=provider.complete("findings",{
                "original_question":question,
                "validated_intent":state["intent"].model_dump(mode="json"),
                "analysis_plan":state["plan"],
                "authorized_store_aliases":stores,
                "verified_observations":[{k:v for k,v in obs.items() if k!="id"} for obs in state["projection"]],
                "allowed_finding_contracts":options,
            })
            return {"drafts":Findings.model_validate(raw)}
        except ValidationError:
            raise ModelFailure("FINDINGS_INVALID") from None

    def validate_findings(state):
        return {"findings":_validated(state["drafts"],state["projection"],shop_aliases,state["intent"].focus,scope)}

    def generate(state):
        limitations=["七天为上海时区完整自然日。","不同来源不存在跨库原子快照。","未知数据不能用于数字推断。",
                     "访问量和确认订单并非同一人群，不能据此得出用户转化率或因果结论。",
                     "确认金额按分，未含净收入或外部支付渠道对账。","建议仅供人工复核，未执行任何业务动作。"]
        report=Report(task_id=envelope.task_id,run_id=envelope.run_id,generation_id=envelope.generation_id,
            fence=envelope.fence,start=envelope.start,end=envelope.end,shops=state["shops"],findings=state["findings"],
            coverage_warnings=state["coverage"],
            question=question,intent={"focus":state["intent"].focus,"window":"PREVIOUS_SEVEN_DAYS",
                "store_count":len(stores)},plan=state["plan"],model_usage=provider.usage.snapshot(),limitations=limitations)
        return {"report":report.model_dump(mode="json",exclude_unset=True)}

    def checkpoint(state):
        body=canonical(state["report"])
        if len(body)>LIMIT:
            raise ModelFailure("EVIDENCE_INVALID")
        try:
            result=parse_object(_json_response(http,"POST",f"{envelope.checkpoint_base}/checkpoint/{envelope.run_id}",
                4096,headers={"X-Checkpoint-Permit":envelope.checkpoint_token},content=body))
            return {"saved_checkpoint":result["checkpoint_id"]}
        except (httpx.HTTPError,KeyError):
            raise ModelFailure("CHECKPOINT_OUTCOME_UNKNOWN") from None

    graph=StateGraph(dict)
    steps=(("understand_intent",understand),("validate_scope",validate_scope),("plan_analysis",plan_analysis),
           ("collect_evidence",collect),("verify_evidence",verify),("analyze_business",analyze),
           ("validate_findings",validate_findings),("generate_report",generate),("persist_checkpoint",checkpoint))
    # Dict state outputs preserve prior fields explicitly.
    previous=START
    for name,node in steps:
        graph.add_node(name,lambda state, fn=node: {**state,**fn(state)})
        graph.add_edge(previous,name)
        previous=name
    graph.add_edge(previous,END)
    return graph.compile().invoke({},config={"recursion_limit":12})
