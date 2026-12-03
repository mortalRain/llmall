import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from next57_live_adapter import Bridge, STAGES, validate_request, validate_result, watch


def request(stage="ANALYSIS", message="m1"):
    data = {
        "conversationId": "c1", "taskId": "t1", "threadId": "th1", "messageId": message,
        "stage": stage, "facts": [{"ref": "a", "metric": "trade_paid_orders", "shopId": "708", "value": 12}],
    }
    if stage in {"DRAFT", "REVISE"}:
        data["terms"] = {"shopId": "708", "budgetCents": 12000, "discountCents": 500}
    return data


def response(data):
    result = {"observations": [{"ref": "a", "value": 12}], "explanation": [{"code": "COMPARE_PAID", "refs": ["a"]}]}
    if "terms" in data:
        result["terms"] = data["terms"]
        result["explanation"] = [{"code": "LIMITED_VOUCHER", "refs": ["a"]}]
    return result


class BridgeTest(IsolatedAsyncioTestCase):
    async def test_three_turn_budget_reserves_no_analysis_call(self):
        with TemporaryDirectory() as directory:
            async def send(data):
                return SimpleNamespace(response_metadata={"model_name": "deepseek-flash", "finish_reason": "stop"},
                    usage_metadata={"input_tokens": 120, "output_tokens": 30},
                    content=json.dumps(response(data)), tool_calls=[])

            bridge = Bridge(Path(directory), send, stages=STAGES[1:])
            assert (await bridge.handle(request("ANALYSIS"), 1))["code"] == "LIVE_SCOPE_REJECTED"
            assert (await bridge.handle(request("FOLLOWUP"), 1))["status"] == "OK"
            self.assertEqual(bridge.journal["limits"]["requests"], 3)
            self.assertEqual(bridge.journal["limits"]["outputTokensPerRequest"], 900)
            self.assertNotIn("peakUsd", bridge.journal["limits"])

    async def test_reserves_before_sending_and_caps_four_attempts(self):
        with TemporaryDirectory() as directory:
            spool = Path(directory)

            async def send(data):
                journal = json.loads((spool / "calls.json").read_text())
                self.assertEqual(journal["requests"][-1]["status"], "RESERVED")
                return SimpleNamespace(
                    response_metadata={"model_name": "deepseek-v4.1-flash-1017", "finish_reason": "stop"},
                    usage_metadata={"input_tokens": 120, "output_tokens": 30},
                    content=json.dumps(response(data)), tool_calls=[],
                )

            bridge = Bridge(spool, send)
            for index, stage in enumerate(("ANALYSIS", "FOLLOWUP", "DRAFT", "REVISE"), 1):
                result = await bridge.handle(request(stage, f"m{index}"), 1.0)
                self.assertEqual(result["status"], "OK")
            denied = await bridge.handle(request("REVISE", "m5"), 1.0)
            self.assertEqual(denied["code"], "LIVE_BUDGET_EXHAUSTED")
            journal = json.loads((spool / "calls.json").read_text())
            self.assertEqual(len(journal["requests"]), 4)
            self.assertEqual(journal["limits"]["providerContextTokens"], 1_048_576)
            self.assertNotIn("reservedInputTokens", journal["requests"][0])
            self.assertEqual(journal["requests"][0]["inputTokens"], 120)
            self.assertEqual(journal["requests"][0]["peakUsd"], "0.000072")
            with self.assertRaises(FileExistsError):
                Bridge(spool, send)

    async def test_unknown_charge_freezes_further_sends(self):
        with TemporaryDirectory() as directory:
            async def send(data):
                raise RuntimeError("private-text-must-not-leak")

            spool = Path(directory)
            bridge = Bridge(spool, send)
            denied = await bridge.handle(request(), 1.0)
            self.assertEqual(denied["code"], "MODEL_PROTOCOL_ERROR")
            frozen = await bridge.handle(request("FOLLOWUP", "m2"), 1.0)
            self.assertEqual(frozen["code"], "LIVE_BUDGET_FROZEN")
            journal = (spool / "calls.json").read_text()
            self.assertNotIn("private-text-must-not-leak", journal)
            self.assertEqual(len(json.loads(journal)["requests"]), 1)

    def test_recommendation_must_cite_target_and_match_terms(self):
        data = request("DRAFT")
        result = response(data)
        data["facts"][0]["shopId"] = "707"
        with self.assertRaises(ValueError):
            validate_result(data, result)
        data["facts"][0]["shopId"] = "708"
        result["terms"] = {**data["terms"], "budgetCents": 13000}
        with self.assertRaises(ValueError):
            validate_result(data, result)

    async def test_watcher_correlates_ready_request_response_and_journal(self):
        with TemporaryDirectory() as directory:
            async def send(data):
                return SimpleNamespace(
                    response_metadata={"model_name": "deepseek-flash", "finish_reason": "stop"},
                    usage_metadata={"input_tokens": 120, "output_tokens": 30},
                    content=json.dumps(response(data)), tool_calls=[],
                )

            spool = Path(directory)
            key = "2" * 32
            bridge = Bridge(spool, send)
            watcher = asyncio.create_task(watch(spool, bridge, 1))
            await asyncio.sleep(0)
            self.assertTrue((spool / "READY").is_file())
            temporary = spool / "outgoing.tmp"
            temporary.write_text(json.dumps(request()), encoding="utf-8")
            temporary.replace(spool / f"{key}.request.json")
            await watcher
            result = json.loads((spool / f"{key}.response.json").read_text())
            self.assertEqual(result["status"], "OK")
            journal = json.loads((spool / "calls.json").read_text())
            self.assertEqual(journal["requests"][0]["requestKey"], key)

class RedemptionEvidenceTest(IsolatedAsyncioTestCase):
    def test_claims_cannot_support_redemption_watch(self):
        data = request()
        data["facts"][0]["metric"] = "coupon_claimed"
        result = response(data)
        result["explanation"] = [{"code": "WATCH_REDEMPTIONS", "refs": ["a"]}]
        with self.assertRaises(ValueError):
            validate_result(data, result)
        result["explanation"][0]["refs"] = []
        self.assertEqual(validate_result(data, result), result)

    def test_redemption_watch_requires_observed_evidence_when_available(self):
        data = request()
        data["facts"][0]["metric"] = "coupon_used"
        validate_request(data)
        result = response(data)
        result["explanation"] = [{"code": "WATCH_REDEMPTIONS", "refs": ["a"]}]
        self.assertEqual(validate_result(data, result), result)
        result["explanation"][0]["refs"] = []
        with self.assertRaises(ValueError):
            validate_result(data, result)
