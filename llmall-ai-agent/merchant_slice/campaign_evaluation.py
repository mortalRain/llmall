"""Evaluate the campaign from authenticated, store-scoped transaction observations."""
from hashlib import sha256
import json
from typing import Annotated, Literal, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field, NaiveDatetime, StringConstraints, model_validator


SOURCES = {
    "claims": "promotion.user_voucher",
    "orders": "trade.order",
    "payments": "pay.pay_order",
    "redemptions": "trade.order.verify_time",
    "refunds": "trade.order + user.balance_flow",
    "restored": "promotion.user_voucher + promotion.voucher_order_cancel + user.balance_flow",
}
Metric = Literal["claims", "orders", "payments", "redemptions", "refunds", "restored"]
NumericId = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,18}$")]


class CampaignEvidence(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    metric: Metric
    source: str
    value: int = Field(ge=0)
    id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class CampaignTaskBinding(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    taskId: UUID
    runId: UUID
    reportId: UUID
    ownerDecisionId: UUID


class CampaignObservations(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    proposalId: UUID
    shopId: NumericId
    voucherId: NumericId
    status: Literal["SYNTHETIC_CAMPAIGN_PUBLISHED"]
    startsAt: NaiveDatetime
    endsAt: NaiveDatetime
    observedAt: NaiveDatetime
    evidence: list[CampaignEvidence] = Field(min_length=6, max_length=6)
    taskBinding: CampaignTaskBinding | None = None

    @model_validator(mode="after")
    def verify_evidence(self):
        if not self.startsAt < self.endsAt or self.observedAt < self.startsAt:
            raise ValueError("CAMPAIGN_WINDOW_INVALID")
        if {item.metric: item.source for item in self.evidence} != SOURCES:
            raise ValueError("CAMPAIGN_SOURCE_INVALID")
        if len({item.id for item in self.evidence}) != len(self.evidence):
            raise ValueError("CAMPAIGN_EVIDENCE_DUPLICATED")
        facts = {item.metric: item.value for item in self.evidence}
        if (facts["payments"] > facts["orders"] or (facts["orders"] and not facts["claims"])
                or facts["redemptions"] + facts["refunds"] > facts["payments"]
                or facts["restored"] > facts["refunds"]):
            raise ValueError("CAMPAIGN_COUNT_INCONSISTENT")
        return self


class EvaluationState(TypedDict, total=False):
    observations: CampaignObservations
    report: dict
    trace: list[str]


def monitor(state: EvaluationState):
    data = state["observations"]
    wire = data.model_dump(mode="json", exclude_none=True)
    identity = {key: value for key, value in wire.items() if key != "observedAt"}
    identity["evidence"] = sorted(identity["evidence"], key=lambda fact: fact["metric"])
    review_id = sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {
        "trace": ["monitor"],
        "report": {
            **wire,
            "campaignId": data.voucherId,
            "reviewId": review_id,
            "metrics": {item.metric: item.value for item in data.evidence},
        },
    }


def evaluate(state: EvaluationState):
    report = state["report"]
    facts = report["metrics"]
    paid = facts["payments"]
    report = {
        **report,
        "effectStatus": "OBSERVATIONAL_ONLY",
        "redemptionRateBps": (10000 * facts["redemptions"] // paid) if paid else None,
        "findings": [{
            "kind": "OBSERVED_FACT",
            "statement": (
                f"领取 {facts['claims']} 张，关联订单 {facts['orders']} 笔，确认支付 {paid} 笔，"
                f"核销 {facts['redemptions']} 笔，完成退款 {facts['refunds']} 笔，"
                f"当前仍可用的已退还优惠券 {facts['restored']} 张。"
            ),
            "evidenceIds": [item["id"] for item in report["evidence"]],
        }],
        "limitations": [
            "本报告覆盖隔离合成活动截至取数时的观察结果。",
            "未设置对照组。增量转化、利润和平台补贴冲回政策证据不足。",
        ],
    }
    return {"report": report, "trace": [*state["trace"], "evaluate"]}


def finish(state: EvaluationState):
    return {"trace": [*state["trace"], "finish"]}


workflow = StateGraph(EvaluationState)
workflow.add_node("monitor", monitor)
workflow.add_node("evaluate", evaluate)
workflow.add_node("finish", finish)
workflow.add_edge(START, "monitor")
workflow.add_edge("monitor", "evaluate")
workflow.add_edge("evaluate", "finish")
workflow.add_edge("finish", END)
campaign_graph = workflow.compile()


def evaluate_campaign(observations: CampaignObservations):
    state = campaign_graph.invoke({"observations": observations})
    return {**state["report"], "trace": state["trace"]}
