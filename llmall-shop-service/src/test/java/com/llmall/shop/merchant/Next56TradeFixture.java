package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.sql.DriverManager;
import java.time.LocalDateTime;
import java.util.UUID;
import java.util.zip.GZIPInputStream;

/** Standalone fixture driver for the Docker Java transaction demonstration. */
public final class Next56TradeFixture {
    private static final UUID SAMPLE = UUID.fromString("ca77bbd5-c07c-4d39-abc9-e0833179dc56");

    public static void main(String[] args) throws Exception {
        UUID proposalId = args.length == 2 ? UUID.fromString(args[1]) : SAMPLE;
        JsonNode golden;
        try (var stream = new GZIPInputStream(Next56TradeFixture.class
                .getResourceAsStream("/merchant-marketing-wp53-golden.json.gz"))) {
            golden = MerchantLedger.JSON.readTree(stream);
        }
        JsonNode draft = golden.path("proposals").get(0);
        long shopId = Long.parseLong(draft.path("shopId").asText());
        JsonNode validation = MerchantMarketingRules.check(draft, golden.path("budget"));
        String hash = MerchantLedger.hex(MerchantLedger.hash(MerchantLedger.bytes(draft)));
        try (var mysql = DriverManager.getConnection(
                "jdbc:mysql://db:3306/llmall-shop?allowPublicKeyRetrieval=true&sslMode=DISABLED&serverTimezone=Asia/Shanghai",
                "root", System.getenv("NEXT56_FIXTURE_DB_PASSWORD"))) {
            mysql.setAutoCommit(false);
            if ("observe".equals(args[0])) {
                System.out.println(IsolatedCampaignPublisher.observe(mysql, proposalId, shopId, hash));
                return;
            }
            ObjectNode row = MerchantLedger.JSON.createObjectNode().put("proposalId", proposalId.toString())
                    .put("shopId", Long.toString(shopId)).put("version", 1)
                    .put("amountCents", validation.path("maxCostCents").longValue())
                    .put("proposalContentHash", hash).put("status", "SIMULATED_EXECUTION_RECORDED");
            row.set("content", draft);
            var audit = row.putArray("audit");
            audit.addObject().put("eventType", "SIMULATED_APPROVED").put("actorRole", "OWNER").put("eventId", "fixture");
            audit.addObject().put("eventType", "SIMULATED_EXECUTION_RECORDED").putObject("details")
                    .put("approvalDecisionId", "fixture").put("proposalContentHash", hash).set("validation", validation);
            var plan = IsolatedCampaignPublisher.plan(proposalId, 1, row, LocalDateTime.now().withNano(0));
            JsonNode receipt = IsolatedCampaignPublisher.publish(mysql, proposalId, plan);
            mysql.commit();
            JsonNode replay = IsolatedCampaignPublisher.publish(mysql, proposalId, plan);
            if (!receipt.equals(replay)) throw new IllegalStateException("Publication replay changed");
            mysql.rollback();
            ((ObjectNode) receipt).put("shopId", Long.toString(shopId)).put("idempotencyVerified", true)
                    .put("evidenceScope", "SYNTHETIC_GOLDEN_APPROVAL_FIXTURE");
            System.out.println(receipt);
        }
    }
}
