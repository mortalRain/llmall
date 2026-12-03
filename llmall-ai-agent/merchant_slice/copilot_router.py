"""Bounded domain routing for Copilot conversation turns."""
from decimal import Decimal
import re


SHOP_ID = re.compile(r"[1-9][0-9]{0,18}")
SHOP_MENTION = re.compile(r"(?:门店|店铺|店号|shop\s*(?:id)?)\s*[#＃:：]?\s*([0-9]{1,19})(?![0-9])", re.I)
MONEY = r"([0-9]{1,7}(?:\.[0-9]{1,2})?)\s*(?:元|块)?"
BUDGET = re.compile(r"预算\s*(?:从|为|是|不超过|控制在|最多|上限|降低到|调到|到|改为)?\s*[：:]?\s*" + MONEY)
BUDGET_CHANGE = re.compile(r"预算[^，。；\n]{0,24}?(?:降低到|降低至|降到|调到|调为|改为|改成|调整到|调整为|减少到|降至|至|到)\s*" + MONEY)
DISCOUNT = re.compile(r"(?:优惠金额|优惠力度|每张优惠|每券优惠|优惠|折扣券|立减|满减)\s*(?:降低到|降低至|降到|降至|调整到|调整为|调到|改为|改成|到|为|是)?\s*[：:]?\s*" + MONEY)
DURATION = re.compile(r"(?:活动周期|活动持续|活动做|持续|有效期|周期)\s*(?:为|是|设为|调整为)?\s*([1-9][0-9]?)\s*天")
WINDOW = re.compile(r"(?:最近|过去|近)\s*([1-9][0-9]?)\s*天")
GOAL = re.compile(r"(?:目标(?:是|为|改为|调整为)?|希望|想提高|想改善)\s*[：:]?\s*([^，。；\n]{2,150})")
REVIEW = re.compile(r"复盘|活动.*(?:效果|结果|怎么样|表现|数据)|(?:活动|刚才).*(?:领券|核销|退款)")
FOLLOWUP = re.compile(r"为什么|为啥|原因|依据|风险|优先改善|哪家|有何不同|差异|这个问题|怎么判断")
REANALYZE = re.compile(r"重新|再分析|重新诊断")
ANALYSIS_FAILURES = {"FAILED", "CANCELLED", "UNKNOWN", "RESULT_VERIFICATION_REQUIRED"}
KNOWLEDGE = {
    "优惠券": "领取表示优惠券进入用户可用券列表，核销表示已支付的券关联订单完成使用。活动复盘应分别核对领取、关联订单、支付、核销、退款与退券事实。",
    "支付": "下单量记录已创建的关联订单，支付量记录已经确认支付的订单。退款量记录已经完成退款的订单。比较转化率时，应使用相同门店和观察窗口的统计口径。",
    "活动": "当前隔离业务链路支持门店优惠券活动。草案通过预算和策略校验后可提交提案，OWNER 在审批卡操作后，系统重新验证身份、提案和预算，再执行发布。",
    "复盘": "复盘汇总观察窗口内的交易事实。缺少对照组时只能描述已观察到的结果。可靠成本和补贴冲回证据也是计算活动收益所需的条件。",
}


def _money(match):
    return int(Decimal(match[1]) * 100) if match else None


def _answer(report, target_ids):
    statements = []
    for finding in (report or {}).get("findings", [])[:8]:
        if target_ids and str(finding["shop_id"]) not in target_ids:
            continue
        evidence = finding.get("evidence_ids") or []
        if not evidence:
            continue
        statement = "；".join(finding[key] for key in ("issue", "possible_cause", "action") if finding.get(key))
        if statement:
            refs = "、".join(map(str, evidence[:4]))
            statements.append(f"门店 {finding['shop_id']}：{statement}。证据：{refs}。")
    metric_labels = {"pv_7d": "访问量", "trade_paid_orders": "交易确认支付", "coupon_claimed": "领券数"}
    for shop in (report or {}).get("shops", []):
        if target_ids and str(shop["shop_id"]) not in target_ids:
            continue
        facts = [f"{metric_labels[item['metric']]} {item['value']}（{item['id']}）"
                 for item in shop.get("items", []) if item.get("metric") in metric_labels
                 and item.get("status") == "AVAILABLE" and type(item.get("value")) is int and item.get("id")]
        if facts:
            statements.append(f"门店 {shop['shop_id']} 的同窗观察：" + "、".join(facts[:3]) + "。")
    if statements:
        return "\n".join(statements)
    return "当前报告缺少足以解释该问题的门店证据。可以核对报告中的样本量与数据覆盖后再判断。"


def route(text, view, context):
    """Return (dispatch, params, reply, saved context) from the authorized conversation."""
    stage = view.get("stage")
    shops = view["shopIds"]
    report = view.get("report")
    draft = view.get("draft") or {}
    analyzing = stage == "EXECUTE_TOOLS" and view.get("taskId") and view.get("taskState") not in ANALYSIS_FAILURES
    target_ids = set(SHOP_MENTION.findall(text))
    for item in (report or {}).get("shops", []):
        if item.get("shop_name") and item["shop_name"] in text:
            target_ids.add(str(item["shop_id"]))
    if not target_ids.issubset(shops):
        return "NONE", {}, "这条消息中的目标门店不在当前会话范围内。请选择已授权的门店。", context
    if len(target_ids) > 1 and "营销" in text:
        return "NONE", {}, "请选定一家门店制定营销方案。可以先比较这几家门店的经营报告。", context
    if re.search(r"同意|批准|驳回|审批通过|同意发布|直接发布|立刻发布", text):
        return "NONE", {}, "请在方案卡确认草案，正式审批和发布请使用已登录 OWNER 的审批卡。", context
    if REVIEW.search(text):
        if stage == "WAIT_REVIEW":
            return "REVIEW", {}, None, context
        if view.get("review"):
            return "NONE", {}, "本次活动的交易事实、观察窗口和局限已保存在本会话的复盘卡中。", context
        if "方式" in text or "怎么" in text or "如何" in text:
            return "NONE", {}, KNOWLEDGE["复盘"], context
        return "NONE", {}, "当前会话没有已发布的活动。发布后可回到这里查询该活动的交易结果。", context
    if re.search(r"(?:状态|进度|发布了吗|审批了吗)", text) and view.get("proposal"):
        status = {
            "OWNER_APPROVAL_INTERRUPT": "当前提案已提交，等待 OWNER 决策。",
            "REVALIDATE": "当前提案已批准，等待校验并发布。",
            "WAIT_REVIEW": "活动已发布，可以查询经营表现。",
        }.get(stage, "当前提案和活动结果已记录在会话卡片中。")
        return "NONE", {}, status, context
    if FOLLOWUP.search(text) and draft and re.search(r"方案|草案|优惠|预算|风险", text):
        refs = "、".join(draft.get("evidenceRefs", [])[:4])
        evidence = f"草案证据：{refs}。" if refs else "这份草案的证据以方案卡为准。"
        return "NONE", {}, (
            f"门店 {draft['shopId']} 的草案按预算上限 {draft['budgetCents'] / 100:.2f} 元"
            f"与单张优惠 {draft['discountCents'] / 100:.2f} 元重新校验。"
            "限量发放可限制最高成本，活动成效仍需用真实交易复盘。"
            + evidence
        ), context
    if FOLLOWUP.search(text) and report and not REANALYZE.search(text):
        return "NONE", {}, _answer(report, target_ids), context

    knowledge_question = re.search(r"什么是|是什么|有什么区别|如何计算|怎么算|怎么定义|什么规则|有哪些|能做什么|怎么区分|怎么审批|如何审批", text)
    if knowledge_question:
        pairs = [
            (r"核销|领取|领券|优惠券", "优惠券"),
            (r"支付|订单|退款|转化", "支付"),
            (r"营销|活动|预算|审批", "活动"),
        ]
        for pattern, topic in pairs:
            if re.search(pattern, text):
                return "NONE", {}, KNOWLEDGE[topic], context

    budget, discount = _money(BUDGET_CHANGE.search(text) or BUDGET.search(text)), _money(DISCOUNT.search(text))
    duration, goal = DURATION.search(text), GOAL.search(text)
    marketing = re.search(r"营销|促销|优惠方案|发券|营销方案|制定方案|调整方案|修改方案", text)
    terms = bool(target_ids or budget is not None or discount is not None or duration or goal)
    if marketing or (context.get("marketingPending") and terms) or (
            draft and (terms or re.search(r"降低一些|优惠小一点|优惠力度.*降低", text))):
        if stage in {"OWNER_APPROVAL_INTERRUPT", "REVALIDATE", "WAIT_REVIEW"}:
            return "NONE", {}, "方案已进入审批或执行。当前活动和已提交提案的条件以业务卡片为准。", context
        updated = {**context, "marketingPending": True}
        if len(target_ids) == 1 or len(shops) == 1:
            updated["shopId"] = next(iter(target_ids), shops[0])
        if budget is not None:
            updated["budgetCents"] = budget
        if discount is not None:
            updated["discountCents"] = discount
        elif draft.get("discountCents") and re.search(r"优惠(?:金额|力度)?.{0,8}(?:降低|减少|小一些|小一点)", text):
            old = draft["discountCents"]
            updated["discountCents"] = max(1, old * 4 // 5) if old > 1 else 0
        if duration:
            updated["durationDays"] = int(duration[1])
        if goal:
            updated["goal"] = goal[1].strip()
        missing = []
        if not updated.get("shopId"):
            missing.append("目标门店")
        if "budgetCents" not in updated:
            missing.append("预算上限")
        if not updated.get("goal"):
            missing.append("希望改善的指标")
        if missing:
            return "NONE", {}, "制定营销方案还需要" + "和".join(missing) + "，请告诉我这些条件。", updated
        if any(updated.get(field, 1) < 1 for field in ("budgetCents", "discountCents")):
            return "NONE", {}, "预算和优惠金额必须为正数，请提供新的金额。", context
        params = {key: updated[key] for key in ("shopId", "budgetCents", "discountCents", "durationDays", "goal")
                  if key in updated}
        if stage == "WAIT_USER_CONFIRMATION":
            if updated["shopId"] != str(draft.get("shopId")):
                return "NONE", {}, "每份草案绑定一家门店。请新建会话为另一家门店制定方案。", context
            if not terms and updated.get("discountCents") == draft.get("discountCents"):
                return "NONE", {}, "草案已在方案卡中。可以告诉我需要调整的预算、优惠或活动周期。", context
            return "REVISE", params, None, updated
        if stage == "GENERATE_OR_REVISE_DRAFT":
            if not any(str(shop["shop_id"]) == updated["shopId"] for shop in report.get("shops", [])):
                return "NONE", {}, "当前报告缺少目标门店的数据。请先重新分析该门店。", updated
            return "DRAFT", params, None, updated
        if analyzing:
            return "REFRESH", {}, None, updated
        return "ANALYZE", {**params, "goal": updated.get("goal") or text, "windowDays": 7}, None, updated

    if re.search(r"分析|诊断|最近|经营情况|经营数据|比较|优先改善|趋势|表现|经营如何|经营怎么样", text):
        if analyzing:
            return "REFRESH", {}, None, context
        if (report and target_ids.issubset({str(shop["shop_id"]) for shop in report.get("shops", [])})
                and not REANALYZE.search(text)):
            return "NONE", {}, _answer(report, target_ids), context
        if stage in {"WAIT_USER_CONFIRMATION", "OWNER_APPROVAL_INTERRUPT", "REVALIDATE", "WAIT_REVIEW"}:
            return "NONE", {}, "当前会话有正在处理的方案或活动。可以新建对话进行独立分析。", context
        window = WINDOW.search(text)
        if (window and int(window[1]) != 7) or re.search(r"(?:近|过去|最近)(?:[一两三二四五六七八九十\d]+个?月|[两三二四五六七八九十\d]+个?周)", text):
            return "NONE", {}, "经营数据工具当前提供最近七个完整自然日的分析。请确认是否按这个时间范围分析。", context
        return "ANALYZE", {"goal": text, "windowDays": 7, "shopIds": sorted(target_ids) or shops}, None, {}

    return "NONE", {}, "我可以解释经营指标、分析本会话门店、制定优惠活动或复盘已发布活动。你希望先了解哪一项？", context
