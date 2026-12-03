package com.llmall.shop.merchant;

import com.llmall.common.exception.CommonException;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

class CopilotCampaignTermsTest {
    private static final com.fasterxml.jackson.databind.JsonNode BASE = MerchantLedger.json(
            "{\"quantity\":20,\"maxCostCents\":2000,\"unitDiscountCents\":100,\"portfolioBudgetCents\":20000}");

    @Test void reducedDiscountKeepsTheOriginalQuantityAndHonorsTheRevisedBudget() {
        var terms = CopilotCampaignTerms.terms(BASE, 15000, 75);
        assertEquals(15000, terms.path("budgetCents").asLong());
        assertEquals(75, terms.path("discountCents").asLong());
        assertEquals(1500, terms.path("costCents").asLong());
    }

    @Test void rejectsAnUnsupportedDiscountOrAllocation() {
        assertThrows(CommonException.class, () -> CopilotCampaignTerms.terms(BASE, 500, 75));
        assertThrows(CommonException.class, () -> CopilotCampaignTerms.terms(BASE, Long.MAX_VALUE, 75));
        assertThrows(CommonException.class, () -> CopilotCampaignTerms.terms(BASE, 15000, 101));
    }
}
