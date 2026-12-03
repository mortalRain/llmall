import pytest

from .copilot_live import LiveTurnError, Mailbox, validate_result


def test_live_values_must_match_the_authorized_java_fact():
    request = {"stage": "ANALYSIS", "facts": [{"ref": "F1", "shopId": "707", "metric": "pv_7d", "value": 1750}]}
    result = {"status": "OK", "model": "deepseek-flash", "observations": [{"ref": "F1", "value": 1751}],
              "explanation": [{"code": "COMPARE_TRAFFIC", "refs": ["F1"]}]}
    with pytest.raises(LiveTurnError):
        validate_result(request, result)
    result["observations"][0]["value"] = 1750
    assert validate_result(request, result) == result


def test_live_proposal_cannot_relax_the_merchants_terms():
    terms = {"shopId": "708", "budgetCents": 15000, "discountCents": 80}
    request = {"stage": "REVISE", "terms": terms,
               "facts": [{"ref": "F1", "shopId": "708", "metric": "pv_7d", "value": 2170}]}
    result = {"status": "OK", "model": "deepseek-flash", "observations": [{"ref": "F1", "value": 2170}],
              "explanation": [{"code": "CONTROL_COST", "refs": ["F1"]}],
              "terms": {**terms, "budgetCents": 20000}}
    with pytest.raises(LiveTurnError):
        validate_result(request, result)
    result["terms"] = terms
    assert validate_result(request, result) == result


def test_watch_is_forward_looking_without_redemptions_and_does_not_render_claims():
    facts = [{"ref": "F1", "shopId": "708", "metric": "coupon_claimed", "value": 99}]
    request = {"facts": facts}
    result = {"status": "OK", "model": "deepseek-flash", "observations": [{"ref": "F1", "value": 99}],
              "explanation": [{"code": "WATCH_REDEMPTIONS", "refs": ["F1"]}]}
    with pytest.raises(LiveTurnError):
        validate_result(request, result)
    result["explanation"][0]["refs"] = []
    rendered = Mailbox.render("FOLLOWUP", "key", facts, {"F1": "claims"}, validate_result(request, result))
    assert "待观察" in rendered["text"] and "99" not in rendered["text"]
    assert rendered["modelUsage"]["evidenceRefs"] == []


def test_watch_renders_verified_redemption_count_including_zero():
    facts = [{"ref": "F1", "shopId": "708", "metric": "coupon_used", "value": 0}]
    result = {"status": "OK", "model": "deepseek-flash", "observations": [{"ref": "F1", "value": 0}],
              "explanation": [{"code": "WATCH_REDEMPTIONS", "refs": ["F1"]}]}
    rendered = Mailbox.render("FOLLOWUP", "key", facts, {"F1": "use-time"}, validate_result({"facts": facts}, result))
    assert "核销数 0" in rendered["text"]
    assert rendered["modelUsage"]["evidenceRefs"] == ["use-time"]
