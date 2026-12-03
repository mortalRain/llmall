package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.llmall.common.exception.CommonException;

import java.sql.Connection;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDateTime;
import java.util.UUID;

/** Projects an approved Dry Run to the existing paid ordinary voucher contract. */
final class IsolatedCampaignPublisher {
    private static final String TABLE = "`llmall-promotion`.next56_campaign";

    private IsolatedCampaignPublisher() {}

    static Plan plan(UUID proposalId, int expectedVersion, JsonNode row, LocalDateTime start) {
        String hash = row.path("proposalContentHash").asText();
        if (!proposalId.toString().equals(row.path("proposalId").asText())
                || expectedVersion != row.path("version").asInt()
                || !"SIMULATED_EXECUTION_RECORDED".equals(row.path("status").asText())
                || !hash.matches("[a-f0-9]{64}")) throw conflict();
        JsonNode approval = event(row.path("audit"), "SIMULATED_APPROVED");
        JsonNode dryRun = event(row.path("audit"), "SIMULATED_EXECUTION_RECORDED").path("details");
        JsonNode validation = dryRun.path("validation");
        if (!"OWNER".equals(approval.path("actorRole").asText())
                || approval.path("eventId").asText().isEmpty()
                || !approval.path("eventId").asText().equals(dryRun.path("approvalDecisionId").asText())
                || !hash.equals(dryRun.path("proposalContentHash").asText())
                || !"PASS".equals(validation.path("javaDecisionValidationStatus").asText())) throw conflict();

        JsonNode draft = row.at("/content/snapshot/marketingProposal");
        long price = positive(draft.path("payValueCents"));
        JsonNode copilotTerms = row.at("/content/copilotTerms");
        long faceValue = copilotTerms.isMissingNode() ? positive(draft.path("actualValueCents"))
                : price + positive(copilotTerms.path("discountCents"));
        long quantity = positive(draft.path("quantity"));
        long subsidy = faceValue - price;
        if (price > Integer.MAX_VALUE || faceValue > Integer.MAX_VALUE || subsidy <= 0
                || quantity > 100 || quantity != positive(validation.path("quantity"))
                || subsidy != positive(validation.path("unitDiscountCents"))
                || subsidy * quantity != positive(validation.path("maxCostCents"))) throw conflict();
        long reservation = positive(row.path("amountCents"));
        if (copilotTerms.isMissingNode() ? subsidy * quantity != reservation
                : faceValue > positive(draft.path("actualValueCents")) || subsidy * quantity > reservation
                || subsidy * quantity != positive(copilotTerms.path("costCents"))
                || subsidy * quantity > positive(copilotTerms.path("budgetCents")))
            throw conflict();
        Duration duration;
        long shopId;
        try {
            duration = Duration.between(Instant.parse(validation.path("campaignStartAt").asText()),
                    Instant.parse(validation.path("campaignEndAt").asText()));
            shopId = Long.parseLong(row.path("shopId").asText());
        } catch (java.time.DateTimeException | NumberFormatException invalid) {
            throw conflict();
        }
        if (shopId <= 0 || duration.isNegative() || duration.isZero()
                || duration.compareTo(Duration.ofDays(7)) > 0) throw conflict();
        return new Plan(shopId, expectedVersion, hash, price, faceValue, (int) quantity, start, start.plus(duration));
    }

    static ObjectNode publish(Connection connection, UUID proposalId, Plan plan) throws SQLException {
        try (var request = connection.prepareStatement("SELECT voucher_id,shop_id,proposal_version,proposal_hash,"
                + "starts_at,ends_at FROM " + TABLE + " WHERE proposal_id=? FOR UPDATE")) {
            request.setQueryTimeout(4);
            request.setString(1, proposalId.toString());
            try (var rows = request.executeQuery()) {
                if (rows.next()) {
                    if (rows.getLong("shop_id") != plan.shopId || rows.getInt("proposal_version") != plan.version
                            || !plan.hash.equals(rows.getString("proposal_hash"))) throw conflict();
                    return receipt(proposalId, rows.getLong("voucher_id"),
                            rows.getObject("starts_at", LocalDateTime.class), rows.getObject("ends_at", LocalDateTime.class));
                }
            }
        }

        long voucherId;
        try (var request = connection.prepareStatement("INSERT INTO `llmall-promotion`.voucher "
                + "(shop_id,title,rules,pay_value,actual_value,type,status) VALUES(?,?,?,?,?,0,1)",
                Statement.RETURN_GENERATED_KEYS)) {
            request.setQueryTimeout(4);
            request.setLong(1, plan.shopId);
            request.setString(2, "NEXT56 模拟门店活动券");
            ObjectNode rules = MerchantLedger.JSON.createObjectNode();
            rules.putObject("next56Campaign").put("startsAt", plan.start.toString())
                    .put("endsAt", plan.end.toString()).put("quantity", plan.quantity);
            request.setString(3, rules.toString());
            request.setLong(4, plan.price);
            request.setLong(5, plan.faceValue);
            request.executeUpdate();
            try (var keys = request.getGeneratedKeys()) {
                if (!keys.next()) throw new SQLException("Voucher identity unavailable");
                voucherId = keys.getLong(1);
            }
        }
        try (var request = connection.prepareStatement("INSERT INTO " + TABLE
                + "(proposal_id,voucher_id,shop_id,proposal_version,proposal_hash,starts_at,ends_at) VALUES(?,?,?,?,?,?,?)")) {
            request.setQueryTimeout(4);
            request.setString(1, proposalId.toString());
            request.setLong(2, voucherId);
            request.setLong(3, plan.shopId);
            request.setInt(4, plan.version);
            request.setString(5, plan.hash);
            request.setObject(6, plan.start);
            request.setObject(7, plan.end);
            if (request.executeUpdate() != 1) throw new SQLException("Voucher publication unavailable");
        }
        return receipt(proposalId, voucherId, plan.start, plan.end);
    }

    private static ObjectNode receipt(UUID proposalId, long voucherId, LocalDateTime start, LocalDateTime end) {
        return MerchantLedger.JSON.createObjectNode()
                .put("proposalId", proposalId.toString()).put("voucherId", Long.toString(voucherId))
                .put("status", "SYNTHETIC_CAMPAIGN_PUBLISHED")
                .put("startsAt", start.toString()).put("endsAt", end.toString());
    }

    static ObjectNode observe(Connection connection, UUID proposalId, long shopId, String hash) throws SQLException {
        String query = "SELECT c.voucher_id,c.starts_at,c.ends_at,"
                + "COUNT(DISTINCT v.id) claims,COUNT(o.id) orders,"
                + "SUM(p.pay_success_time IS NOT NULL) payments,"
                + "SUM(p.pay_success_time IS NOT NULL AND o.status=7 AND o.verify_time IS NOT NULL) redemptions,"
                + "SUM(o.status=5 AND p.pay_success_time IS NOT NULL AND f.change_amount=o.total_fee) refunds,"
                + "SUM(o.status=5 AND p.pay_success_time IS NOT NULL AND f.change_amount=o.total_fee "
                + "AND x.order_id IS NOT NULL AND v.status=1 AND v.order_id=o.id "
                + "AND (v.expire_time IS NULL OR v.expire_time>NOW())) restored "
                + "FROM " + TABLE + " c "
                + "LEFT JOIN `llmall-promotion`.voucher_purchase vp ON vp.voucher_id=c.voucher_id AND vp.shop_id=c.shop_id "
                + "AND vp.state='ISSUED' AND vp.create_time>=c.starts_at AND vp.create_time<c.ends_at "
                + "LEFT JOIN `llmall-promotion`.user_voucher v ON v.id=vp.user_voucher_id AND v.voucher_id=c.voucher_id "
                + "AND v.shop_id=c.shop_id AND v.user_id=vp.user_id "
                + "LEFT JOIN `llmall-trade`.`order` o ON o.voucher_id=v.id AND o.shop_id=c.shop_id AND o.user_id=v.user_id "
                + "AND o.create_time>=vp.create_time AND o.create_time<c.ends_at "
                + "LEFT JOIN `llmall-pay`.pay_order p ON p.biz_order_no=o.id AND p.biz_user_id=o.user_id "
                + "AND p.amount=o.total_fee AND p.status IN (2,3) AND p.is_delete=0 "
                + "LEFT JOIN `llmall-user`.balance_flow f ON f.user_id=o.user_id AND f.biz_type='REFUND' "
                + "AND f.biz_no=CONCAT('ORDER_REFUND:',o.id) "
                + "LEFT JOIN `llmall-promotion`.voucher_order_cancel x ON x.user_voucher_id=v.id AND x.order_id=o.id "
                + "WHERE c.proposal_id=? AND c.shop_id=? AND c.proposal_hash=? "
                + "GROUP BY c.voucher_id,c.starts_at,c.ends_at";
        try (var request = connection.prepareStatement(query)) {
            request.setQueryTimeout(4);
            request.setString(1, proposalId.toString());
            request.setLong(2, shopId);
            request.setString(3, hash);
            try (var rows = request.executeQuery()) {
                if (!rows.next()) throw new CommonException("CAMPAIGN_NOT_PUBLISHED", 404);
                ObjectNode report = receipt(proposalId, rows.getLong("voucher_id"),
                        rows.getObject("starts_at", LocalDateTime.class), rows.getObject("ends_at", LocalDateTime.class));
                report.put("shopId", Long.toString(shopId));
                report.put("observedAt", LocalDateTime.now().withNano(0).toString());
                var evidence = report.putArray("evidence");
                String[][] metrics = {
                        {"claims", "promotion.user_voucher"},
                        {"orders", "trade.order"},
                        {"payments", "pay.pay_order"},
                        {"redemptions", "trade.order.verify_time"},
                        {"refunds", "trade.order + user.balance_flow"},
                        {"restored", "promotion.user_voucher + promotion.voucher_order_cancel + user.balance_flow"}
                };
                for (String[] metric : metrics) {
                    ObjectNode fact = MerchantLedger.JSON.createObjectNode().put("metric", metric[0])
                            .put("source", metric[1]).put("value", rows.getLong(metric[0]));
                    fact.put("id", MerchantLedger.hex(MerchantLedger.hash(MerchantLedger.bytes(
                            java.util.List.of(proposalId.toString(), report.path("voucherId").asText(), fact.deepCopy())))));
                    evidence.add(fact);
                }
                return report;
            }
        }
    }

    private static JsonNode event(JsonNode audit, String eventType) {
        for (JsonNode row : audit) if (eventType.equals(row.path("eventType").asText())) return row;
        throw conflict();
    }

    private static long positive(JsonNode value) {
        if (!value.isIntegralNumber() || !value.canConvertToLong() || value.longValue() <= 0) throw conflict();
        return value.longValue();
    }

    private static CommonException conflict() {
        return new CommonException("CAMPAIGN_PUBLICATION_CONFLICT", 409);
    }

    static final class Plan {
        final long shopId, price, faceValue;
        final int version, quantity;
        final String hash;
        final LocalDateTime start, end;

        Plan(long shopId, int version, String hash, long price, long faceValue, int quantity,
             LocalDateTime start, LocalDateTime end) {
            this.shopId = shopId;
            this.version = version;
            this.hash = hash;
            this.price = price;
            this.faceValue = faceValue;
            this.quantity = quantity;
            this.start = start;
            this.end = end;
        }
    }
}
