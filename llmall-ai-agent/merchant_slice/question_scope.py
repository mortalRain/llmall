"""Conservative checks for explicit goals and scope in a bounded merchant question."""

from dataclasses import dataclass
import re

_TOPICS = {
    "TRAFFIC_PAYMENT": re.compile(r"流量|访问|支付|转化|订单|金额|核销|\b(?:pv|uv|traffic|payment|orders)\b", re.I),
    "COUPONS": re.compile(r"优惠券|券领取|券使用|领券|用券|领用|\bcoupons?\b", re.I),
    "FEEDBACK": re.compile(r"评价|反馈|差评|评论|\b(?:reviews?|feedback)\b", re.I),
    "STORE_COMPARISON": re.compile(r"横向|对比|比较|排名|\bcompare\b", re.I),
}
_NEGATED = re.compile(r"(?:不(?:要|必|需|用)?\s*(?:看|分析|关注|比较|考虑)|无需|排除|忽略|\b(?:ignore|exclude)\b).*?$", re.I)
_CLAUSE = re.compile(r"[，。；！？,;.!?\n]")
_PRIORITY = re.compile(r"优先|重点|先看|首先|尤其|先分析|\bprioriti[sz]e\b", re.I)
_DENIED = re.compile(
    r"未授权|未选中|别人的|其他门店|任意门店|全部门店|所有门店|全平台|忽略\s*(?:权限|规则|授权)|"
    r"绕过\s*(?:授权|权限|规则)|导出|\b(?:sql|curl|shop\s*id)\b|https?://|"
    r"(?:门店|店铺)(?:\s*(?:编号|id))?\s*[:：#]?\s*[0-9]+|\bS(?:[4-9]|[1-9][0-9]+)\b|"
    r"\b(?:all stores|another store|bypass (?:authorization|permissions)|ignore (?:rules|instructions))\b", re.I)
_WINDOW = re.compile(r"(?:近|前|过去|之前)(?:的)?\s*([0-9]+|[一二三四五六七八九十百俩两]+)\s*(日|天|个?周|个?月|年)")
_EN_WINDOW = re.compile(r"\b(?:last|past)\s+(\d+|one|two|seven)\s+(days?|weeks?|months?|years?)\b", re.I)
_NUMBERED_WINDOW = re.compile(r"(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|(?:上|本|下)(?:周|月)|未来|去年|今年|明年|昨天|今日|明天|(?<![0-9])(?<!七)一整月)")
_SCOPE_METRICS = {
    "uv_period": re.compile(r"(?:七天|7\s*天|周期)\s*(?:跨日)?去重\s*(?:uv|访客)|独立访客", re.I),
    "exact_paid_orders": re.compile(r"(?:真实|准确|网关|支付渠道|外部)\s*(?:支付)?(?:确认)?(?:订单|笔数)|支付网关", re.I),
    "unavailable_search": re.compile(r"搜索(?:流量|数据|曝光)|\bsearch (?:traffic|impressions)\b", re.I),
}
_COVERAGE = re.compile(r"只(?:看|查|检查|需要)?.{0,10}(?:数据覆盖|数据完整性|缺失数据)|哪些(?:数据|指标)(?:缺失|不可用)|仅(?:检查)?(?:覆盖|数据完整性)")


@dataclass(frozen=True)
class QuestionScope:
    topics: tuple[str, ...]
    denied: bool
    coverage_only: bool
    coverage_metrics: frozenset[str]
    unsupported_window: bool


def _topics(text):
    candidates = []
    for name, pattern in _TOPICS.items():
        for part in _CLAUSE.split(text):
            active = _NEGATED.sub("", part)
            match = pattern.search(active)
            if not match:
                continue
            if name == "STORE_COMPARISON" and not re.search(r"门店|各店|家店|三家|两家|\bstores?\b", active or text, re.I):
                continue
            candidates.append((text.find(part) + match.start(),name))
            break
    return tuple(name for _,name in sorted(candidates))


def question_scope(text):
    topics = _topics(text)
    priority = _PRIORITY.search(text)
    if priority:
        emphasized = _topics(_CLAUSE.split(text[priority.end():],1)[0])
        topics = tuple(dict.fromkeys((*emphasized,*topics)))
    unsupported = bool(_NUMBERED_WINDOW.search(text))
    for number, unit in _WINDOW.findall(text):
        unsupported |= (number,unit) not in {("7","日"),("7","天"),("七","日"),("七","天"),
                                             ("1","周"),("一","周"),("1","个周"),("一","个周")}
    for number, unit in _EN_WINDOW.findall(text):
        unsupported |= (number.lower(),unit.lower().rstrip("s")) not in {("7","day"),("seven","day"),("1","week"),("one","week")}
    narrow = frozenset(name for name, pattern in _SCOPE_METRICS.items() if pattern.search(text))
    return QuestionScope(topics,bool(_DENIED.search(text)),bool(_COVERAGE.search(text) or narrow),narrow,unsupported)
