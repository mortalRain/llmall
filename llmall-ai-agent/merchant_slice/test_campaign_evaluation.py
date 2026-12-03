import json
import unittest

if __package__:
    from .campaign_evaluation import CampaignObservations, evaluate_campaign
else:
    from campaign_evaluation import CampaignObservations, evaluate_campaign


def observations():
    sources = {
        "claims": "promotion.user_voucher",
        "orders": "trade.order",
        "payments": "pay.pay_order",
        "redemptions": "trade.order.verify_time",
        "refunds": "trade.order + user.balance_flow",
        "restored": "promotion.user_voucher + promotion.voucher_order_cancel + user.balance_flow",
    }
    return {
        "proposalId": "c93cb180-f013-425e-a4f8-e2899eceb990",
        "shopId": "707", "voucherId": "12", "status": "SYNTHETIC_CAMPAIGN_PUBLISHED",
        "startsAt": "2026-12-02T15:00:00", "endsAt": "2026-12-03T15:00:00",
        "observedAt": "2026-12-02T16:00:00",
        "evidence": [
            {"metric": metric, "source": source, "value": value, "id": str(index) * 64}
            for index, ((metric, source), value) in enumerate(zip(sources.items(), [2, 2, 2, 1, 1, 1]))
        ],
    }


class CampaignEvaluationTest(unittest.TestCase):
    def test_review_preserves_task_approval_and_stable_fact_identity(self):
        data = observations()
        data["taskBinding"] = {
            "taskId": "36669e62-ac40-42c3-a337-faaa6dffd2bc",
            "runId": "1ad218b5-89a8-4e4c-80e8-10efbf2916c1",
            "reportId": "8212871b-0c0a-4267-a271-e293aa199ab3",
            "ownerDecisionId": "73dd5672-225a-4e6a-a939-5b4554830021",
        }
        first = evaluate_campaign(CampaignObservations.model_validate_json(json.dumps(data)))
        self.assertEqual(first["taskBinding"], data["taskBinding"])
        self.assertEqual(first["campaignId"], data["voucherId"])
        self.assertEqual(len(first["reviewId"]), 64)
        data["observedAt"] = "2026-12-02T16:05:00"
        again = evaluate_campaign(CampaignObservations.model_validate_json(json.dumps(data)))
        self.assertEqual(first["reviewId"], again["reviewId"])

    def test_report_uses_exact_transaction_facts_and_cites_every_metric(self):
        data = observations()
        report = evaluate_campaign(CampaignObservations.model_validate_json(json.dumps(data)))
        self.assertEqual(report["metrics"], dict(zip(
            ("claims", "orders", "payments", "redemptions", "refunds", "restored"), [2, 2, 2, 1, 1, 1]
        )))
        self.assertEqual(report["trace"], ["monitor", "evaluate", "finish"])
        self.assertEqual(report["effectStatus"], "OBSERVATIONAL_ONLY")
        self.assertEqual(report["findings"][0]["evidenceIds"], [row["id"] for row in data["evidence"]])

    def test_impossible_totals_and_duplicate_witnesses_are_rejected(self):
        for index, value in [(1, 1), (3, 2), (5, 2), (0, True)]:
            with self.subTest(index=index, value=value), self.assertRaises(ValueError):
                data = observations()
                data["evidence"][index]["value"] = value
                CampaignObservations.model_validate_json(json.dumps(data))
        data = observations()
        data["evidence"][-1]["id"] = data["evidence"][0]["id"]
        with self.assertRaises(ValueError):
            CampaignObservations.model_validate_json(json.dumps(data))


if __name__ == "__main__":
    unittest.main()
