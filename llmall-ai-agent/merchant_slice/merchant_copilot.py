"""Checkpointed parent workflow and scoped conversation operations for the Java Copilot API."""
from datetime import datetime, timezone
import re
from typing import TypedDict
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

if __package__:
    from .copilot_router import FOLLOWUP, SHOP_ID, route
    from .copilot_live import LiveTurnError
else:
    from copilot_router import FOLLOWUP, SHOP_ID, route
    from copilot_live import LiveTurnError


class CopilotError(ValueError):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status


class Conversation(TypedDict, total=False):
    metadata: dict


class Workflow(TypedDict, total=False):
    steps: list[str]
    result: dict


def _stage(name):
    def mark(state):
        return {"steps": [*state.get("steps", []), name]}
    return mark


def _wait(name):
    def collect(_):
        return {"result": interrupt({"stage": name})}
    return collect


def _workflow(saver):
    graph = StateGraph(Workflow)
    nodes = (
        "AUTHORIZE", "UNDERSTAND_GOAL", "EXECUTE_TOOLS", "VERIFY_EVIDENCE", "DIAGNOSE",
        "GENERATE_OR_REVISE_DRAFT", "VALIDATE_PROPOSAL", "WAIT_USER_CONFIRMATION",
        "OWNER_APPROVAL_INTERRUPT", "RESUME_OWNER_DECISION", "REVALIDATE",
        "JAVA_CAMPAIGN_PUBLISH", "WAIT_REVIEW", "MONITOR", "EVALUATE", "FINISH",
    )
    for name in nodes:
        graph.add_node(name, _stage(name))
    for source, target in (
        (START, "AUTHORIZE"), ("AUTHORIZE", "UNDERSTAND_GOAL"),
        ("UNDERSTAND_GOAL", "EXECUTE_TOOLS"), ("VERIFY_EVIDENCE", "DIAGNOSE"),
        ("DIAGNOSE", "GENERATE_OR_REVISE_DRAFT"), ("VALIDATE_PROPOSAL", "WAIT_USER_CONFIRMATION"),
        ("JAVA_CAMPAIGN_PUBLISH", "WAIT_REVIEW"), ("MONITOR", "EVALUATE"),
        ("EVALUATE", "FINISH"), ("FINISH", END),
    ):
        graph.add_edge(source, target)

    for stage, successor in (
        ("EXECUTE_TOOLS", "VERIFY_EVIDENCE"),
        ("GENERATE_OR_REVISE_DRAFT", "VALIDATE_PROPOSAL"),
        ("WAIT_USER_CONFIRMATION", None),
        ("OWNER_APPROVAL_INTERRUPT", "RESUME_OWNER_DECISION"),
        ("REVALIDATE", "JAVA_CAMPAIGN_PUBLISH"),
        ("WAIT_REVIEW", "MONITOR"),
    ):
        name = "await_" + stage.lower()
        graph.add_node(name, _wait(stage))
        if stage != "GENERATE_OR_REVISE_DRAFT":
            graph.add_edge(stage, name)
        if successor:
            graph.add_edge(name, successor)

    graph.add_conditional_edges("GENERATE_OR_REVISE_DRAFT",
                                lambda state: state["result"]["action"] == "REVISE",
                                {True: "VALIDATE_PROPOSAL", False: "await_generate_or_revise_draft"})
    graph.add_conditional_edges("await_wait_user_confirmation", lambda state: state["result"]["action"],
                                {"REVISE": "GENERATE_OR_REVISE_DRAFT", "CONFIRM": "OWNER_APPROVAL_INTERRUPT"})
    graph.add_conditional_edges("RESUME_OWNER_DECISION", lambda state: state["result"]["action"],
                                {"APPROVE": "REVALIDATE", "REJECT": "FINISH"})
    return graph.compile(checkpointer=saver)


def _snapshot_graph(saver):
    graph = StateGraph(Conversation)
    graph.add_edge(START, END)
    return graph.compile(checkpointer=saver)


def _cfg(thread):
    return {"configurable": {"thread_id": thread}}


def _iso():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _uuid(value):
    try:
        return type(value) is str and str(UUID(value)) == value
    except ValueError:
        return False


def _shop_ids(value):
    if type(value) is not list or any(type(i) is not str or not SHOP_ID.fullmatch(i) for i in value):
        raise CopilotError(422, "SHOP_SCOPE_INVALID")
    if len(set(value)) != len(value):
        raise CopilotError(422, "SHOP_SCOPE_INVALID")
    return value


def _as_object(value):
    return value if type(value) is dict else {}


UI_ACTIONS = {
    "CONFIRM": ("WAIT_USER_CONFIRMATION", "确认营销草案"),
    "APPROVE": ("OWNER_APPROVAL_INTERRUPT", "在审批卡批准提案"),
    "REJECT": ("OWNER_APPROVAL_INTERRUPT", "在审批卡驳回提案"),
    "RESUME": ("REVALIDATE", "校验并发布已批准活动"),
    "REFRESH": ("EXECUTE_TOOLS", "查询经营分析进度"),
}
REPLIES = {
    "ANALYZE": "经营分析已提交。可以查看真实任务状态，报告就绪后会显示门店诊断和证据。",
    "REFRESH": "经营分析仍在处理。当前进度以任务状态为准。",
    "DRAFT": "草案已生成并通过业务校验。可以继续调整预算、优惠或活动周期，满意后请在方案卡确认。",
    "REVISE": "已根据本轮目标调整草案并重新校验。请查看最新预算和优惠条件。",
    "CONFIRM": "正式提案已提交，等待 OWNER 在审批卡中决定。",
    "APPROVE": "隔离模拟审批已通过，尚未发布真实营销活动。",
    "REJECT": "已保存 OWNER 的驳回。本次流程已结束。",
    "RESUME": "活动已在隔离环境发布。产生交易后，可以问我活动效果。",
    "REVIEW": "已按实际交易事实完成复盘。复盘卡显示观察窗口、证据和结果局限。",
}
RECORD_KEYS = ("conversationId", "title", "updatedAt", "shopIds", "messages", "taskId", "threadId",
               "report", "taskState", "draft", "candidatePlan", "proposal", "approval", "campaign",
               "review", "error", "goal", "windowDays", "analysisShopIds", "pendingMessageId", "pendingAction",
               "archivedTasks")
ARCHIVED_TASK_KEYS = ("taskId", "threadId", "taskState", "goal", "stage", "report", "draft", "proposal", "campaign", "review")


class Copilot:
    """The caller serializes one actor's operations inside a single database transaction."""

    def __init__(self, saver, live_model=None):
        self.snapshots = _snapshot_graph(saver)
        self.workflow = _workflow(saver)
        self.live_model = live_model

    def handle(self, query):
        if type(query) is not dict:
            raise CopilotError(422, "COPILOT_INPUT")
        actor = query.get("actor")
        if type(actor) is not str or not actor or len(actor) > 128:
            raise CopilotError(422, "ACTOR_INVALID")
        allowed = set(_shop_ids(query.get("allowed")))
        index = _cfg(str(uuid5(NAMESPACE_URL, "llmall:copilot:index:" + actor)))
        items = self.snapshots.get_state(index).values.get("metadata", {})
        op = query.get("op")
        if op == "CREATE":
            shops = _shop_ids(query.get("shopIds"))
            if not 1 <= len(shops) <= 3 or not set(shops).issubset(allowed):
                raise CopilotError(403, "SHOP_SCOPE_DENIED")
            conversation = str(uuid4())
            record = {"conversationId": conversation, "title": "新的经营对话", "updatedAt": _iso(),
                      "shopIds": shops, "messages": [], "turns": {}, "context": {}}
            self._save(record)
            self.snapshots.invoke({"metadata": {**items, conversation: shops}}, index)
            return self._view(record)
        if op == "LIST":
            items = [self._record(conversation) for conversation, shops in items.items()
                     if set(shops).issubset(allowed)]
            summaries = [{key: item[key] for key in ("conversationId", "title", "updatedAt", "shopIds")}
                         for item in items if item]
            return sorted(summaries, key=lambda item: item["updatedAt"], reverse=True)
        conversation = query.get("conversationId")
        if not _uuid(conversation) or conversation not in items or not set(items[conversation]).issubset(allowed):
            raise CopilotError(404, "CONVERSATION_NOT_FOUND")
        record = self._record(conversation)
        if not record or not set(record["shopIds"]).issubset(allowed):
            raise CopilotError(404, "CONVERSATION_NOT_FOUND")
        if op == "GET":
            return self._view(record)
        message = query.get("messageId")
        if not _uuid(message):
            raise CopilotError(422, "MESSAGE_ID_INVALID")
        if op == "TURN":
            return self._turn(record, message, query)
        if op == "UPDATE":
            return self._update(record, message, query.get("patch"))
        raise CopilotError(422, "COPILOT_OPERATION_INVALID")

    def _record(self, conversation):
        return self.snapshots.get_state(_cfg(conversation)).values.get("metadata")

    def _save(self, record):
        self.snapshots.invoke({"metadata": record}, _cfg(record["conversationId"]))

    def _view(self, record):
        view = {key: record[key] for key in RECORD_KEYS if key in record}
        if record.get("threadId"):
            state = self.workflow.get_state(_cfg(record["threadId"]))
            view["graphSteps"] = steps = state.values.get("steps", [])
            view["stage"] = steps[-1] if steps else None
            view["checkpointId"] = state.config["configurable"].get("checkpoint_id")
            if state.interrupts:
                view["interrupt"] = state.interrupts[0].value["stage"]
        return view

    def _message(self, record, message, role, text, model_usage=None):
        entry = {"messageId": message, "role": role, "text": text}
        if model_usage is not None:
            entry["modelUsage"] = model_usage
        record["messages"] = [*record["messages"], entry]
        record["updatedAt"] = _iso()

    def _ask_live(self, record, message, stage, **settings):
        try:
            return self.live_model.answer(record, message, stage, **settings)
        except (LiveTurnError, OSError) as error:
            raise CopilotError(503, "COPILOT_LIVE_OUTCOME_UNVERIFIED") from error

    def _turn(self, record, message, query):
        text, action, reason, binding = (query.get(key) for key in ("text", "action", "reason", "binding"))
        if action is not None:
            if type(action) is not str or action not in UI_ACTIONS or text is not None or (
                    reason is not None and (action != "REJECT" or type(reason) is not str or len(reason) > 400)):
                raise CopilotError(422, "COPILOT_ACTION_INVALID")
        elif type(text) is not str or not text.strip() or len(text) > 1600 or reason is not None:
            raise CopilotError(422, "COPILOT_MESSAGE_INVALID")

        original = [text, action, reason] if binding is None else [text, action, reason, binding]
        previous = record["turns"].get(message)
        view = self._view(record)
        if previous:
            if previous["input"] != original:
                raise CopilotError(409, "MESSAGE_CONFLICT")
            if record.get("pendingMessageId") == message:
                return {**view, "action": previous["action"], "params": previous["params"]}
            return {**view, "action": "NONE", "params": {}}
        if record.get("pendingMessageId"):
            raise CopilotError(409, "TURN_PENDING")
        if len(record["turns"]) >= 200:
            raise CopilotError(409, "CONVERSATION_LIMIT")

        model_reply = None
        if action:
            stage, label = UI_ACTIONS[action]
            if action in {"APPROVE", "REJECT", "RESUME"} and binding != _proposal_binding(_as_object(record.get("proposal"))):
                raise CopilotError(409, "PROPOSAL_BINDING")
            if action == "CONFIRM" and binding != {"taskId": record.get("taskId"),
                                                    "draftRevision": _as_object(record.get("draft")).get("revision")}:
                raise CopilotError(409, "DRAFT_BINDING")
            allowed_now = view.get("stage") == stage and (action != "REFRESH" or record.get("taskId"))
            dispatch = action if allowed_now else "NONE"
            params = {"reason": reason} if reason else {}
            reply = None if allowed_now else "当前业务状态无法执行此操作，请查看最新业务卡片。"
        else:
            label = text.strip()
            dispatch, params, reply, context = route(label, view, record["context"])
            if dispatch != "REVISE":
                record["context"] = context
            if self.live_model is not None and dispatch in {"DRAFT", "REVISE"}:
                draft = record.get("draft", {})
                terms = {"shopId": params["shopId"], "budgetCents": params["budgetCents"],
                         "discountCents": params.get("discountCents", draft.get("discountCents", 100))}
                model_reply, validated_terms = self._ask_live(record, message, dispatch, terms=terms)
                params = {**params, **validated_terms}
            elif (self.live_model is not None and dispatch == "NONE" and view.get("report")
                    and not view.get("draft") and reply and reply.startswith("门店 ") and FOLLOWUP.search(label)):
                model_reply, _ = self._ask_live(record, message, "FOLLOWUP")
                reply = model_reply["text"]

        if dispatch == "ANALYZE":
            if view.get("taskId"):
                archived = {key: view[key] for key in ARCHIVED_TASK_KEYS if key in view}
                record["archivedTasks"] = [*record.get("archivedTasks", []), archived][-8:]
            for key in ("taskId", "report", "taskState", "draft", "candidatePlan", "proposal", "approval",
                        "campaign", "review", "error"):
                record.pop(key, None)
            record["threadId"] = str(uuid4())
            record["goal"] = params["goal"]
            record["windowDays"] = params["windowDays"]
            record["analysisShopIds"] = params.get("shopIds", record["shopIds"])
            self.workflow.invoke({}, _cfg(record["threadId"]), durability="sync")
        if not record["messages"]:
            record["title"] = label[:34]
        self._message(record, message, "user", label)
        turn = {"input": original, "action": dispatch, "params": params}
        if model_reply is not None:
            turn["modelReply"] = model_reply
        record["turns"] = {**record["turns"], message: turn}
        if dispatch != "NONE":
            record["pendingMessageId"] = message
            record["pendingAction"] = dispatch
        elif reply:
            self._message(record, str(uuid4()), "assistant", reply, model_reply and model_reply["modelUsage"])
        self._save(record)
        return {**self._view(record), "action": dispatch, "params": params}

    def _update(self, record, message, patch):
        turns = record["turns"]
        if message not in turns or turns[message]["action"] == "NONE":
            raise CopilotError(409, "TURN_RECEIPT_UNKNOWN")
        if record.get("pendingMessageId") != message:
            return self._view(record)
        if type(patch) is not dict:
            raise CopilotError(422, "COPILOT_RECEIPT_INVALID")
        action = turns[message]["action"]
        if patch.get("error"):
            record["error"] = patch["error"]
            if action in {"ANALYZE", "REFRESH"} and patch.get("taskId"):
                self._apply_receipt(record, action, {key: patch.get(key) for key in ("taskId", "taskState")})
        else:
            self._apply_receipt(record, action, patch)
            record.pop("error", None)
        model_reply = None
        if not patch.get("error"):
            model_reply = turns[message].get("modelReply")
            if (self.live_model is not None and self.live_model.live_analysis
                    and action in {"ANALYZE", "REFRESH"} and patch.get("report")):
                model_reply, _ = self._ask_live(record, message, "ANALYSIS", report=patch["report"])
        record.pop("pendingMessageId")
        record.pop("pendingAction")
        reply = model_reply["text"] if model_reply else patch.get("assistantText")
        if type(reply) is not str or not reply or len(reply) > 3000:
            if patch.get("error"):
                reply = "本次操作未完成。请查看业务状态后重试。"
            elif action in {"ANALYZE", "REFRESH"} and patch.get("report"):
                reply = "经营分析已完成。可以查看报告证据、追问诊断依据，或为指定门店制定营销方案。"
            else:
                reply = REPLIES[action]
        self._message(record, str(uuid4()), "assistant", reply, model_reply and model_reply["modelUsage"])
        self._save(record)
        return self._view(record)

    def _apply_receipt(self, record, action, patch):
        task = record.get("taskId")
        proposal = _as_object(record.get("proposal"))
        confirm = _as_object(patch.get("proposal"))
        approval = _as_object(patch.get("approval"))
        campaign = _as_object(patch.get("campaign"))
        review = _as_object(patch.get("review"))
        fields = ()
        receipt = None
        if action in {"ANALYZE", "REFRESH"}:
            next_task = patch.get("taskId", task)
            if not _uuid(next_task) or (task and task != next_task):
                raise CopilotError(409, "TASK_BINDING")
            record["taskId"] = next_task
            report = _as_object(patch.get("report"))
            if report:
                report_shops = {str(_as_object(shop).get("shop_id")) for shop in report.get("shops", [])}
                findings = [*report.get("findings", []), *report.get("coverage_warnings", [])]
                reference_shops = {str(item[key]) for item in findings for key in ("shop_id", "comparison_shop_id")
                                   if item.get(key) is not None}
                if (report.get("task_id") != next_task or not _uuid(report.get("run_id"))
                        or report_shops != set(record["analysisShopIds"]) or not reference_shops.issubset(report_shops)):
                    raise CopilotError(409, "REPORT_BINDING")
                receipt = {"action": action, "taskId": next_task, "runId": report["run_id"]}
            fields = ("taskState", "report")
        elif action in {"DRAFT", "REVISE"}:
            draft = _as_object(patch.get("draft"))
            shop = str(draft.get("shopId"))
            dispatch = record["turns"][record["pendingMessageId"]]["params"]
            if shop not in record["shopIds"] or shop != dispatch.get("shopId"):
                raise CopilotError(409, "DRAFT_BINDING")
            receipt = {"action": action, "shopId": shop}
            fields = ("draft", "candidatePlan")
            record["context"] = {**record["context"], **{key: draft[key] for key in
                                 ("budgetCents", "discountCents", "durationDays", "goal")
                                 if draft.get(key) is not None}}
        elif action == "CONFIRM":
            if (not _uuid(confirm.get("proposalId")) or str(confirm.get("shopId")) != str(record["draft"]["shopId"])
                    or type(confirm.get("version")) is not int or confirm["version"] < 1
                    or not re.fullmatch("[a-f0-9]{64}", str(confirm.get("proposalContentHash")))):
                raise CopilotError(409, "PROPOSAL_BINDING")
            receipt = {"action": action, **_proposal_binding(confirm)}
            fields = ("proposal",)
        elif action in {"APPROVE", "REJECT"}:
            expected = "SIMULATED_APPROVED" if action == "APPROVE" else "SIMULATED_REJECTED"
            details = _as_object(approval.get("details"))
            if (not _uuid(approval.get("eventId")) or approval.get("actorRole") != "OWNER"
                    or approval.get("eventType") != expected or any(
                        details.get(key) != value for key, value in _proposal_binding(proposal).items())
                    or confirm and _proposal_binding(confirm) != _proposal_binding(proposal)):
                raise CopilotError(409, "APPROVAL_BINDING")
            receipt = {"action": action, **_proposal_binding(proposal), "ownerDecisionId": approval["eventId"]}
            fields = ("approval", "proposal")
        elif action == "RESUME":
            binding = _as_object(campaign.get("taskBinding"))
            if (campaign.get("status") != "SYNTHETIC_CAMPAIGN_PUBLISHED"
                    or campaign.get("proposalId") != proposal.get("proposalId")
                    or not SHOP_ID.fullmatch(str(campaign.get("campaignId")))
                    or campaign.get("voucherId") != campaign["campaignId"]
                    or binding.get("taskId") != task or binding.get("runId") != record["report"]["run_id"]
                    or not _uuid(binding.get("reportId"))
                    or binding.get("ownerDecisionId") != record["approval"]["eventId"]
                    or confirm and _proposal_binding(confirm) != _proposal_binding(proposal)):
                raise CopilotError(409, "CAMPAIGN_BINDING")
            receipt = {"action": action, "campaignId": campaign["campaignId"], **binding}
            fields = ("campaign", "proposal")
        elif action == "REVIEW":
            campaign = record["campaign"]
            if (review.get("proposalId") != campaign["proposalId"] or review.get("campaignId") != campaign["campaignId"]
                    or review.get("taskBinding") != campaign["taskBinding"]
                    or review.get("effectStatus") != "OBSERVATIONAL_ONLY"
                    or not re.fullmatch("[a-f0-9]{64}", str(review.get("reviewId")))):
                raise CopilotError(409, "REVIEW_BINDING")
            receipt = {"action": action, "reviewId": review["reviewId"]}
            fields = ("review",)
        if receipt:
            self.workflow.invoke(Command(resume=receipt), _cfg(record["threadId"]), durability="sync")
        for key in fields:
            if patch.get(key) is not None:
                record[key] = patch[key]


def _proposal_binding(proposal):
    return {"proposalId": proposal.get("proposalId"), "proposalVersion": proposal.get("version"),
            "proposalContentHash": proposal.get("proposalContentHash")}
