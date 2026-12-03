package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.llmall.common.exception.CommonException;
import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.time.Instant;
import java.util.zip.GZIPInputStream;

import static org.junit.jupiter.api.Assertions.*;

class MerchantMarketingRulesTest {
    private static JsonNode golden() throws IOException {
        try (var fixture = new GZIPInputStream(MerchantMarketingRulesTest.class
                .getResourceAsStream("/merchant-marketing-wp53-golden.json.gz"))) {
            return MerchantLedger.JSON.readTree(fixture);
        }
    }

    @Test
    void sealedPythonOutputsAgreeWithIndependentJavaCalculation() throws IOException {
        JsonNode golden = golden();
        assertEquals(3, golden.path("proposals").size());
        for (JsonNode proposal : golden.path("proposals")) {
            JsonNode before = proposal.deepCopy();
            JsonNode result = MerchantMarketingRules.check(proposal, golden.path("budget"));
            JsonNode nativeRule = proposal.at("/snapshot/ruleValidationResult");
            assertEquals(nativeRule.path("cost").longValue(), result.path("maxCostCents").longValue());
            assertEquals(nativeRule.path("unitDiscount").longValue(), result.path("unitDiscountCents").longValue());
            assertEquals(20, result.path("quantity").intValue());
            assertEquals("PASS", result.path("javaDecisionValidationStatus").textValue());
            assertEquals("SIMULATION_ONLY", result.path("scope").textValue());
            assertEquals("2099-01-01T00:00:00Z", result.path("campaignStartAt").textValue());
            assertEquals("2099-01-02T00:00:00Z", result.path("campaignEndAt").textValue());
            assertFalse(result.path("executionAllowed").booleanValue());
            assertFalse(result.path("configurationCreated").booleanValue());
            assertFalse(result.path("realMarketingWrites").booleanValue());
            assertEquals("BLOCKED", proposal.at("/snapshot/JavaParityStatus").textValue());
            assertEquals("NOT_VERIFIED", proposal.at("/qualityEvaluation/result_status").textValue());
            assertEquals(before, proposal);
        }
    }

    @Test
    void rejectsExpiredCampaignAndUnsupportedAudience() throws IOException {
        JsonNode golden = golden();
        ObjectNode proposal = first(golden);
        CommonException expired = assertThrows(CommonException.class, () ->
                MerchantMarketingRules.check(proposal, golden.path("budget"), Instant.parse("2099-01-02T00:00:00Z")));
        assertEquals("INVALID_CAMPAIGN_WINDOW", expired.getMessage());
        ((ObjectNode) proposal.at("/snapshot/marketingProposal")).put("targetAudience", "ALL_USERS");
        rejects("MARKETING_BUSINESS_CONDITIONS_MISMATCH", proposal, golden.path("budget"));
    }

    @Test
    void rejectsUnsupportedStrategyAndMismatchedPolicy() throws IOException {
        JsonNode golden = golden();
        ObjectNode proposal = first(golden);
        ((ObjectNode) proposal.path("strategy")).put("selectedStrategyType", "UNSUPPORTED");
        rejects("UNSUPPORTED_MARKETING_STRATEGY", proposal, golden.path("budget"));
        ((ObjectNode) proposal.path("strategy")).put("selectedStrategyType", "STOCK_LIMITED_VOUCHER_PLAN")
                .put("policyVersion", "portfolio-strategy.v2");
        rejects("MARKETING_STRATEGY_VERSION_MISMATCH", proposal, golden.path("budget"));
    }

    @Test
    void rejectsNonIntegerQuantityAndOverLimitDiscount() throws IOException {
        JsonNode golden = golden();
        ObjectNode proposal = first(golden);
        ObjectNode draft = (ObjectNode) proposal.at("/snapshot/marketingProposal");
        draft.put("quantity", 20.0);
        rejects("INVALID_VOUCHER_QUANTITY", proposal, golden.path("budget"));
        draft.put("quantity", 20).put("actualValueCents", 601);
        rejects("INVALID_UNIT_DISCOUNT", proposal, golden.path("budget"));
    }

    @Test
    void rejectsWrongCostEvenWithTruthyNativeResult() throws IOException {
        JsonNode golden = golden();
        ObjectNode proposal = first(golden);
        ((ObjectNode) proposal.at("/snapshot/marketingProposal")).put("quantity", 19);
        assertTrue(proposal.at("/snapshot/ruleValidationResult/accepted").booleanValue());
        rejects("MARKETING_COST_MISMATCH", proposal, golden.path("budget"));

        proposal = first(golden);
        ((ObjectNode) proposal.at("/snapshot/ruleValidationResult")).put("cost", 1999);
        rejects("MARKETING_RULE_PARITY_MISMATCH", proposal, golden.path("budget"));
    }

    @Test
    void rejectsSingleStoreAndPortfolioOverspend() throws IOException {
        JsonNode golden = golden();
        ObjectNode proposal = first(golden);
        ObjectNode row = (ObjectNode) golden.at("/budget/stores/0");
        row.put("candidateAllocationCents", 2001);
        ((ObjectNode) proposal.path("budget")).put("candidateAllocationCents", 2001);
        rejects("MARKETING_STORE_BUDGET_EXCEEDED", proposal, golden.path("budget"));
        row.put("candidateAllocationCents", 2000);
        ((ObjectNode) proposal.path("budget")).put("candidateAllocationCents", 2000);
        ((ObjectNode) golden.path("budget")).put("portfolioBudgetCents", 5999);
        rejects("MARKETING_PORTFOLIO_BUDGET_EXCEEDED", proposal, golden.path("budget"));
    }

    @Test
    void rejectsCrossShopEvidenceVersionAndDatasetTampering() throws IOException {
        JsonNode golden = golden();
        ObjectNode proposal = first(golden);
        proposal.set("snapshot", golden.at("/proposals/1/snapshot"));
        rejects("MARKETING_EVIDENCE_BINDING_MISMATCH", proposal, golden.path("budget"));

        proposal = first(golden);
        ((ObjectNode) proposal.path("snapshot")).put("version", 2);
        rejects("MARKETING_PROPOSAL_VERSION_MISMATCH", proposal, golden.path("budget"));

        proposal = first(golden);
        proposal.put("datasetHash", "a".repeat(64));
        rejects("MARKETING_DATASET_BINDING_MISMATCH", proposal, golden.path("budget"));
    }

    @Test
    void rejectsReboundProofAndChangedSnapshotDigest() throws IOException {
        JsonNode golden = golden();
        ObjectNode proposal = first(golden);
        ObjectNode fact = (ObjectNode) proposal.at("/snapshot/evidencePackage/facts/0");
        fact.put("value", fact.path("value").longValue() + 1);
        rejects("MARKETING_EVIDENCE_BINDING_MISMATCH", proposal, golden.path("budget"));

        proposal = first(golden);
        proposal.put("snapshotHash", "a".repeat(64));
        rejects("MARKETING_SNAPSHOT_HASH_MISMATCH", proposal, golden.path("budget"));

        proposal = first(golden);
        proposal.put("metricsHash", "a".repeat(64));
        rejects("MARKETING_METRICS_HASH_MISMATCH", proposal, golden.path("budget"));
    }

    private static ObjectNode first(JsonNode golden) {
        return golden.at("/proposals/0").deepCopy();
    }

    private static void rejects(String code, JsonNode proposal, JsonNode portfolio) {
        CommonException error = assertThrows(CommonException.class,
                () -> MerchantMarketingRules.check(proposal, portfolio));
        assertEquals(code, error.getMessage());
        assertEquals(422, error.getCode());
    }
}
