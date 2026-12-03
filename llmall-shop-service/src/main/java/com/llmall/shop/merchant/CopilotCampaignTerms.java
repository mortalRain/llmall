package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.llmall.common.exception.CommonException;

/** Allows a conversation to narrow an existing eligible voucher without changing its evidence. */
final class CopilotCampaignTerms {
    private CopilotCampaignTerms() {}

    static ObjectNode terms(JsonNode baseline, long budget, long discount) {
        long quantity = baseline.path("quantity").asLong();
        long originalDiscount = baseline.path("unitDiscountCents").asLong();
        if (quantity < 1 || quantity > 100 || budget < 1 || budget > 100_000_000
                || discount < 1 || discount > originalDiscount)
            throw new CommonException("COPILOT_VOUCHER_LIMIT", 422);
        long cost = discount * quantity;
        long reservation = baseline.path("maxCostCents").asLong();
        if (reservation > budget || cost > reservation)
            throw new CommonException("COPILOT_BUDGET_INSUFFICIENT", 422);
        return MerchantLedger.JSON.createObjectNode().put("budgetCents", budget).put("discountCents", discount)
                .put("quantity", quantity).put("costCents", cost);
    }

    static ObjectNode validate(JsonNode proposal, JsonNode portfolio) {
        ObjectNode baseline = MerchantMarketingReplayRules.check(proposal, portfolio);
        if (!proposal.has("copilotTerms")) return baseline;
        JsonNode requested = proposal.path("copilotTerms");
        if (!requested.path("budgetCents").isIntegralNumber() || !requested.path("discountCents").isIntegralNumber())
            throw new CommonException("COPILOT_VOUCHER_LIMIT", 422);
        ObjectNode effective = terms(baseline, requested.path("budgetCents").asLong(), requested.path("discountCents").asLong());
        // JSONB can normalize integral Java node widths, so compare the stored monetary amounts numerically.
        if (requested.size() != 4 || !requested.path("costCents").isIntegralNumber()
                || !requested.path("quantity").isIntegralNumber()
                || requested.path("costCents").asLong() != effective.path("costCents").asLong()
                || requested.path("quantity").asLong() != effective.path("quantity").asLong())
            throw new CommonException("COPILOT_TERMS_MISMATCH", 422);
        return baseline.put("unitDiscountCents", effective.path("discountCents").asLong())
                .put("maxCostCents", effective.path("costCents").asLong());
    }
}
