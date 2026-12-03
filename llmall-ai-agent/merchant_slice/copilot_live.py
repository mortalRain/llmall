"""Grounded Copilot turns using the separate, isolated development Adapter mailbox."""
from hashlib import sha256
import json
from pathlib import Path
import time
from uuid import uuid4


SHOPS = {"707", "708", "709"}
DATASET = "e66c4d2de97a40066e32589bdf20e82541706ffb2b3a8f5afcf0067dbf37bf0a"
MODELS = {"deepseek-flash", "deepseek-v4.1-flash-1017"}
METRICS = {"pv_7d": "访问量", "trade_paid_orders": "确认支付订单", "coupon_claimed": "领券数",
           "coupon_used": "核销数"}
CLAUSES = {
    "COMPARE_TRAFFIC": "先核对门店流量差异",
    "COMPARE_PAID": "对照同窗确认支付订单",
    "CHECK_COUPONS": "检查领券记录及其适用口径",
    "CONTROL_COST": "按核准上限控制发券成本",
    "LIMITED_VOUCHER": "采用限量券小规模验证",
    "WATCH_REDEMPTIONS": "建议观察后续核销表现",
}
GOALS = {"ANALYSIS": "对比三家合成门店近七天经营数据",
         "FOLLOWUP": "解释上述三家合成门店的经营差异",
         "DRAFT": "为合成门店708拟定提高核销率的限量券方案",
         "REVISE": "保持目标和证据，按明确金额收紧合成门店708的条款"}


class LiveTurnError(ValueError):
    pass


def validate_result(request, result):
    if (type(result) is not dict or result.get("status") != "OK" or result.get("model") not in MODELS):
        raise LiveTurnError("COPILOT_LIVE_OUTCOME_UNVERIFIED")
    facts = {fact["ref"]: fact for fact in request["facts"]}
    observations = result.get("observations")
    explanations = result.get("explanation")
    if not isinstance(observations, list) or not 1 <= len(observations) <= len(facts):
        raise LiveTurnError("COPILOT_LIVE_EVIDENCE_INVALID")
    refs = set()
    for item in observations:
        if not isinstance(item, dict) or set(item) != {"ref", "value"} or type(item["ref"]) is not str:
            raise LiveTurnError("COPILOT_LIVE_EVIDENCE_INVALID")
        ref = item["ref"]
        value = item["value"]
        if ref in refs or ref not in facts or type(value) is not int or value != facts[ref]["value"]:
            raise LiveTurnError("COPILOT_LIVE_EVIDENCE_INVALID")
        refs.add(ref)
    if not isinstance(explanations, list) or not 1 <= len(explanations) <= len(CLAUSES):
        raise LiveTurnError("COPILOT_LIVE_EVIDENCE_INVALID")
    for item in explanations:
        if (not isinstance(item, dict) or set(item) != {"code", "refs"} or type(item["code"]) is not str
                or item["code"] not in CLAUSES or type(item["refs"]) is not list
                or any(type(ref) is not str or ref not in refs for ref in item["refs"])):
            raise LiveTurnError("COPILOT_LIVE_EVIDENCE_INVALID")
        cited = item["refs"]
        if item["code"] == "WATCH_REDEMPTIONS":
            redemptions = {ref for ref, fact in facts.items() if fact["metric"] == "coupon_used"
                           and type(fact["value"]) is int and fact["value"] >= 0}
            if bool(cited) != bool(redemptions) or not set(cited) <= redemptions:
                raise LiveTurnError("COPILOT_LIVE_EVIDENCE_INVALID")
        elif not cited:
            raise LiveTurnError("COPILOT_LIVE_EVIDENCE_INVALID")
    if request.get("terms") != result.get("terms"):
        raise LiveTurnError("COPILOT_LIVE_TERMS_INVALID")
    return result


class Mailbox:
    def __init__(self, directory, *, live_analysis=True):
        self.directory = Path(directory).resolve(strict=True)
        self.live_analysis = live_analysis

    def answer(self, record, message, stage, *, report=None, terms=None):
        report = report if report is not None else record.get("report", {})
        dataset = report.get("marketingEvidence", {}).get("manifest", {}).get("source", {}).get("datasetHash")
        shops = report.get("shops", [])
        if (dataset != DATASET or report.get("task_id") != record.get("taskId")
                or set(record["shopIds"]) != SHOPS or {shop.get("shop_id") for shop in shops} != SHOPS):
            raise LiveTurnError("COPILOT_LIVE_SCOPE_INVALID")
        source_refs, facts = {}, []
        for shop in shops:
            shop_id = shop["shop_id"]
            if terms and shop_id != terms["shopId"]:
                continue
            for item in shop.get("items", []):
                if (item.get("shop_id") == shop_id and item.get("metric") in METRICS
                        and item.get("status") == "AVAILABLE" and type(item.get("value")) is int and item.get("id")
                        and (item["metric"] != "coupon_used" or item["value"] >= 0)):
                    ref = f"F{len(facts) + 1}"
                    facts.append({"ref": ref, "shopId": shop_id, "metric": item["metric"], "value": item["value"]})
                    source_refs[ref] = item["id"]
        if not facts:
            raise LiveTurnError("COPILOT_LIVE_EVIDENCE_INVALID")
        request = {key: record[key] for key in ("conversationId", "taskId", "threadId")}
        request.update(messageId=message, stage=stage, facts=facts, goal=GOALS[stage])
        if terms:
            request["terms"] = terms
        if stage == "REVISE":
            draft = record.get("draft", {})
            request["prior"] = {key: draft[key] for key in ("shopId", "budgetCents", "discountCents")}
        key = sha256(f"{record['conversationId']}:{message}:{stage}".encode()).hexdigest()[:32]
        outgoing = self.directory / f"{key}.request.json"
        incoming = self.directory / f"{key}.response.json"
        encoded = json.dumps(request, ensure_ascii=False, sort_keys=True).encode()
        if outgoing.is_file():
            if outgoing.read_bytes() != encoded:
                raise LiveTurnError("COPILOT_LIVE_MESSAGE_CONFLICT")
        else:
            temp = self.directory / f"{key}.{uuid4().hex}.tmp"
            try:
                temp.write_bytes(encoded)
                temp.replace(outgoing)
            finally:
                temp.unlink(missing_ok=True)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if incoming.is_file():
                try:
                    result = validate_result(request, json.loads(incoming.read_bytes()))
                except (OSError, ValueError) as error:
                    raise LiveTurnError("COPILOT_LIVE_OUTCOME_UNVERIFIED") from error
                return self.render(stage, key, facts, source_refs, result), result.get("terms")
            time.sleep(.05)
        raise LiveTurnError("COPILOT_LIVE_OUTCOME_UNVERIFIED")

    @staticmethod
    def render(stage, key, facts, source_refs, result):
        by_ref = {item["ref"]: item for item in facts}
        lines, refs = [], []
        for clause in result["explanation"]:
            selected = [by_ref[ref] for ref in clause["refs"]]
            values = [f"门店 {item['shopId']} {METRICS[item['metric']]} {item['value']}" for item in selected]
            if not values:
                lines.append("后续核销表现待观察，当前缺少已核验的核销证据。")
            else:
                lines.append(f"{CLAUSES[clause['code']]}。历史证据：" + "、".join(values) + "。"
                             if clause["code"] == "WATCH_REDEMPTIONS"
                             else f"{CLAUSES[clause['code']]}。" + "、".join(values) + "。")
            refs.extend(source_refs[ref] for ref in clause["refs"])
        terms = result.get("terms")
        if terms:
            lines.append(f"建议门店 {terms['shopId']}，预算上限 {terms['budgetCents'] / 100:.2f} 元，"
                         f"单券优惠 {terms['discountCents'] / 100:.2f} 元。")
        return {"text": "\n".join(lines), "modelUsage": {"status": "MODEL_LIVE_GENERATED", "provenance": "DEEPSEEK",
                "stage": stage, "model": result["model"], "requestKey": key,
                "evidenceRefs": list(dict.fromkeys(refs))}}
