package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.llmall.common.exception.CommonException;
import org.junit.jupiter.api.Test;

import java.time.LocalDateTime;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.*;

class IsolatedCampaignPublisherTest {
    private static final UUID PROPOSAL = UUID.fromString("c93cb180-f013-425e-a4f8-e2899eceb990");
    private static final LocalDateTime START = LocalDateTime.parse("2026-12-02T16:00:00");

    @Test void requiresRecordedDryRunAndDurableApproval() {
        JsonNode row = row();
        assertThrows(CommonException.class, () -> IsolatedCampaignPublisher.plan(PROPOSAL, 1, row, START));
        ((com.fasterxml.jackson.databind.node.ObjectNode) row).put("status", "SIMULATED_EXECUTION_RECORDED");
        assertThrows(CommonException.class, () -> IsolatedCampaignPublisher.plan(PROPOSAL, 1, row, START));
    }

    @Test void mapsTheApprovedPriceQuantityAndDurationToTheOrdinaryVoucher() {
        var row = (com.fasterxml.jackson.databind.node.ObjectNode) row();
        row.put("status", "SIMULATED_EXECUTION_RECORDED");
        row.putArray("audit")
                .addObject().put("eventType", "SIMULATED_APPROVED").put("eventId", "1").put("actorRole", "OWNER");
        row.withArray("audit").addObject().put("eventType", "SIMULATED_EXECUTION_RECORDED")
                .putObject("details").put("approvalDecisionId", "1")
                .put("proposalContentHash", "a".repeat(64)).putObject("validation")
                .put("javaDecisionValidationStatus", "PASS").put("quantity", 4)
                .put("maxCostCents", 800).put("unitDiscountCents", 200)
                .put("campaignStartAt", "2099-01-01T00:00:00Z").put("campaignEndAt", "2099-01-02T00:00:00Z");
        var plan = IsolatedCampaignPublisher.plan(PROPOSAL, 1, row, START);
        assertEquals(707, plan.shopId);
        assertEquals(100, plan.price);
        assertEquals(300, plan.faceValue);
        assertEquals(4, plan.quantity);
        assertEquals(START.plusDays(1), plan.end);
        assertThrows(CommonException.class, () -> IsolatedCampaignPublisher.plan(PROPOSAL, 2, row, START));
        row.with("content").with("snapshot").with("marketingProposal").put("actualValueCents", 301);
        assertThrows(CommonException.class, () -> IsolatedCampaignPublisher.plan(PROPOSAL, 1, row, START));
    }

    private static JsonNode row() {
        return MerchantLedger.json("{\"proposalId\":\"" + PROPOSAL + "\",\"shopId\":\"707\","
                + "\"version\":1,\"amountCents\":800,\"proposalContentHash\":\"" + "a".repeat(64) + "\","
                + "\"status\":\"SIMULATED_APPROVED\",\"content\":{\"snapshot\":{\"marketingProposal\":"
                + "{\"payValueCents\":100,\"actualValueCents\":300,\"quantity\":4}}}}");
    }
}
