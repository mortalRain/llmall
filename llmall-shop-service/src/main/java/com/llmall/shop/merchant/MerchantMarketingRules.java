package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.llmall.common.exception.CommonException;

import java.math.BigDecimal;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.TreeMap;

/** Deterministic decision checks against the sealed WP9 draft and WP10 simulation limits. */
final class MerchantMarketingRules {
    private static final String STRATEGY = "STOCK_LIMITED_VOUCHER_PLAN";
    private static final String SIMULATION = "SIMULATION_ONLY";
    private static final String DATASET_VERSION = "NEXT53-SYNTHETIC-V1";
    private static final String BUDGET_POLICY = "portfolio-budget.v1";
    private static final String RULE_POLICY = "merchant-marketing-java.v1";
    private static final String EVIDENCE = "MARKETING_EVIDENCE_BINDING_MISMATCH";
    private static final String STORE_BUDGET = "MARKETING_STORE_BUDGET_EXCEEDED";
    private static final String PORTFOLIO_BUDGET = "MARKETING_PORTFOLIO_BUDGET_EXCEEDED";
    private static final long MAX_MONEY = 9_007_199_254_740_991L;
    // Frozen WP9 LocalJavaRulesSimulator constraints. WP10 may reduce the available budget.
    private static final long WP9_BUDGET_LIMIT = 2000;
    private static final long MAX_UNIT_DISCOUNT = 500;
    private static final long MAX_QUANTITY = 100;
    private static final long MIN_PAY_VALUE = 100;
    private static final BigDecimal MAX_EFFECT = BigDecimal.valueOf(1000);
    private static final Set<String> REASON_CODES = Set.of(
            "SMALL_CAPPED_PILOT", "VERIFIED_TRAFFIC_BASELINE", "PARTIAL_DATA_CAUTION");
    private static final Set<String> RISK_CODES = Set.of(
            "UNCERTAIN_DEMAND", "REDEMPTION_TIMING", "DATA_MISSING");
    private static final Set<String> REQUIRED_ASSUMPTIONS = Set.of(
            "OWNER_MANUAL_REVIEW", "NO_ROI_GUARANTEE", "NO_AUTOMATIC_EXECUTION");
    private static final Instant CAMPAIGN_START = Instant.parse("2099-01-01T00:00:00Z");
    private static final Instant CAMPAIGN_END = Instant.parse("2099-01-02T00:00:00Z");

    private MerchantMarketingRules() {}

    static ObjectNode check(JsonNode proposal) {
        require(proposal != null, "MARKETING_DRAFT_NOT_APPROVABLE");
        return check(proposal, proposal.path("portfolio"));
    }

    static ObjectNode check(JsonNode proposal, JsonNode portfolio) {
        return check(proposal, portfolio, Instant.now());
    }

    static ObjectNode check(JsonNode proposal, JsonNode portfolio, Instant checkedAt) {
        require(proposal != null && portfolio != null, "MARKETING_DRAFT_NOT_APPROVABLE");
        JsonNode snapshot = proposal.path("snapshot");
        JsonNode draft = snapshot.path("marketingProposal");
        JsonNode strategy = proposal.path("strategy");
        String shop = proposal.path("shopId").asText("");
        require(shop.matches("[1-9][0-9]{0,18}") && snapshot.path("shopId").asText("").equals(shop)
                && strategy.path("shopId").asText("").equals(shop), EVIDENCE);
        require("WAITING_APPROVAL".equals(proposal.path("status").textValue())
                && SIMULATION.equals(proposal.path("scope").textValue()), "MARKETING_DRAFT_NOT_APPROVABLE");
        require(STRATEGY.equals(strategy.path("selectedStrategyType").textValue())
                && STRATEGY.equals(draft.path("strategyType").textValue())
                && "SUPPORTED".equals(strategy.path("configurationSupport").textValue())
                && isTrue(strategy.path("budgetEligible")),
                "UNSUPPORTED_MARKETING_STRATEGY");
        require("portfolio-strategy.v1".equals(strategy.path("policyVersion").textValue())
                && BUDGET_POLICY.equals(proposal.at("/budget/policyVersion").textValue())
                && BUDGET_POLICY.equals(portfolio.path("allocationPolicyVersion").textValue()),
                "MARKETING_STRATEGY_VERSION_MISMATCH");
        require("proposal-snapshot.wp9.v1".equals(snapshot.path("snapshotSchemaVersion").textValue())
                && "WAITING_APPROVAL".equals(snapshot.path("status").textValue())
                && integer(snapshot.path("version"), 1), "MARKETING_PROPOSAL_VERSION_MISMATCH");
        require("BLOCKED".equals(snapshot.path("JavaParityStatus").textValue()) && safe(snapshot, "approvalEnabled")
                && safe(strategy, "approvalEnabled") && safe(proposal, "formalApprovalEnabled")
                && isFalse(proposal.path("realMarketingWrites")), "MARKETING_SIMULATION_FLAGS_REQUIRED");

        require(CAMPAIGN_START.isBefore(CAMPAIGN_END) && checkedAt.isBefore(CAMPAIGN_END), "INVALID_CAMPAIGN_WINDOW");
        require("VALIDATE_STOCK_LIMITED_VOUCHER_DEMAND".equals(draft.path("objective").textValue())
                && "SHOP_ELIGIBLE_CUSTOMERS".equals(draft.path("targetAudience").textValue()),
                "MARKETING_BUSINESS_CONDITIONS_MISMATCH");
        require("CNY_FEN".equals(draft.path("currency").textValue()), "INVALID_MARKETING_CURRENCY");
        JsonNode effect = draft.path("expectedEffect");
        require(!effect.isMissingNode(), "missing");
        require(effect.isObject(), "model_type");
        effectLiteral(effect, "kind", "MODEL_GUESS");
        effectLiteral(effect, "metric", "INCREMENTAL_ORDERS");
        BigDecimal effectLow = effectBound(effect.path("low"));
        BigDecimal effectHigh = effectBound(effect.path("high"));
        effectLiteral(effect, "validationStatus", "UNVERIFIED");
        require(effect.size() == 5, "extra_forbidden");
        JsonNode reasonCodes = draft.path("reasonCodes");
        JsonNode riskCodes = draft.path("riskCodes");
        JsonNode assumptions = draft.path("assumptions");
        Set<String> reasons = policyCodes(reasonCodes, REASON_CODES, 1);
        Set<String> risks = policyCodes(riskCodes, RISK_CODES, 1);
        Set<String> assumptionsSeen = policyCodes(assumptions, REQUIRED_ASSUMPTIONS, 3);
        long quantity = amount(draft.path("quantity"), "INVALID_VOUCHER_QUANTITY");
        require(quantity > 0 && quantity <= MAX_QUANTITY, "INVALID_VOUCHER_QUANTITY");
        long pay = amount(draft.path("payValueCents"), "INVALID_UNIT_DISCOUNT");
        long actual = amount(draft.path("actualValueCents"), "INVALID_UNIT_DISCOUNT");
        long unit = actual - pay;
        require(pay >= MIN_PAY_VALUE && unit > 0 && unit <= MAX_UNIT_DISCOUNT, "INVALID_UNIT_DISCOUNT");
        long cost = unit * quantity;
        require(integer(draft.path("budgetAllocationCents"), cost)
                && integer(draft.at("/estimatedCostRangeCents/low"), 0)
                && integer(draft.at("/estimatedCostRangeCents/high"), cost), "MARKETING_COST_MISMATCH");
        require(integer(snapshot.path("budgetLimitCents"), WP9_BUDGET_LIMIT) && cost <= WP9_BUDGET_LIMIT,
                STORE_BUDGET);
        long ceiling = checkPortfolio(proposal.path("budget"), portfolio, shop, cost, unit);
        JsonNode nativeRule = snapshot.path("ruleValidationResult");
        require(isTrue(nativeRule.path("accepted"))
                && "PYTHON_LOCAL_MIRROR".equals(nativeRule.path("source").textValue())
                && integer(nativeRule.path("cost"), cost) && integer(nativeRule.path("unitDiscount"), unit)
                && integer(nativeRule.path("eligibleFactCount"), 1) && integer(nativeRule.path("selectedFactCount"), 1)
                && integer(strategy.path("nativeProposalMaxCostCents"), cost)
                && integer(strategy.path("nativeDiscountUnitCents"), unit), "MARKETING_RULE_PARITY_MISMATCH");
        checkEvidence(proposal, snapshot, draft, shop);
        require(effectLow == null ? effectHigh == null : effectHigh != null && effectLow.compareTo(effectHigh) <= 0,
                "INVALID_FORECAST_RANGE");
        String coverage = snapshot.at("/evidencePackage/dataCoverage").textValue();
        require(effectLow == null || "COMPLETE".equals(coverage),
                "PARTIAL_QUANTITATIVE_EFFECT_FORBIDDEN");
        require(!"PARTIAL".equals(coverage) || risks.contains("DATA_MISSING") && reasons.contains("PARTIAL_DATA_CAUTION"),
                "PARTIAL_DISCLOSURE_REQUIRED");
        require(assumptionsSeen.equals(REQUIRED_ASSUMPTIONS), "MISSING_ASSUMPTIONS");
        require(reasons.size() == reasonCodes.size() && risks.size() == riskCodes.size()
                && assumptionsSeen.size() == assumptions.size(), "DUPLICATE_POLICY_CODE");

        return MerchantLedger.JSON.createObjectNode()
                .put("javaDecisionValidationStatus", "PASS").put("javaDecisionPolicyVersion", RULE_POLICY)
                .put("scope", SIMULATION).put("quantity", quantity).put("unitDiscountCents", unit)
                .put("maxCostCents", cost).put("portfolioBudgetCents", ceiling)
                .put("campaignStartAt", CAMPAIGN_START.toString()).put("campaignEndAt", CAMPAIGN_END.toString())
                .put("targetAudience", "SHOP_ELIGIBLE_CUSTOMERS")
                .put("formalApprovalEnabled", false).put("executionAllowed", false)
                .put("configurationCreated", false).put("realMarketingWrites", false);
    }

    private static void effectLiteral(JsonNode effect, String field, String expected) {
        JsonNode node = effect.path(field);
        require(!node.isMissingNode(), "missing");
        require(expected.equals(node.textValue()), "literal_error");
    }

    private static BigDecimal effectBound(JsonNode value) {
        require(!value.isMissingNode(), "missing");
        if (value.isNull()) return null;
        require(value.isIntegralNumber(), "int_type");
        BigDecimal bound = value.decimalValue();
        require(bound.signum() >= 0, "greater_than_equal");
        require(bound.compareTo(MAX_EFFECT) <= 0, "less_than_equal");
        return bound;
    }

    private static Set<String> policyCodes(JsonNode codes, Set<String> allowed, int minimum) {
        require(!codes.isMissingNode(), "missing");
        require(codes.isArray(), "tuple_type");
        Set<String> distinct = new HashSet<>();
        int validCount = 0;
        for (JsonNode code : codes) {
            if (code.isTextual() && allowed.contains(code.textValue())) {
                distinct.add(code.textValue());
                // WP9's tuple length check counts validated entries, including repetitions.
                require(++validCount <= 3, "too_long");
            }
        }
        require(validCount == codes.size(), "literal_error");
        require(validCount >= minimum, "too_short");
        return distinct;
    }

    private static long checkPortfolio(JsonNode store, JsonNode portfolio, String shop, long cost, long unit) {
        JsonNode stores = portfolio.path("stores");
        require(stores.isArray() && stores.size() >= 2 && stores.size() <= 3 && safe(portfolio, "approvalEnabled")
                && SIMULATION.equals(portfolio.path("status").textValue()), PORTFOLIO_BUDGET);
        long ceiling = amount(portfolio.path("portfolioBudgetCents"), PORTFOLIO_BUDGET);
        long total = 0;
        Set<String> shops = new HashSet<>();
        for (JsonNode row : stores) {
            String id = row.path("shopId").asText("");
            require(id.matches("[1-9][0-9]{0,18}") && shops.add(id), PORTFOLIO_BUDGET);
            long allocation = amount(row.path("candidateAllocationCents"), STORE_BUDGET);
            long cap = amount(row.path("budgetCapCents"), STORE_BUDGET);
            long declaredCap = amount(row.path("declaredStoreCapCents"), STORE_BUDGET);
            require(BUDGET_POLICY.equals(row.path("policyVersion").textValue())
                    && isFalse(row.path("executionAllowed")) && allocation <= cap && cap <= declaredCap
                    && declaredCap == WP9_BUDGET_LIMIT, STORE_BUDGET);
            if (id.equals(shop)) {
                require(row.equals(store), "MARKETING_PORTFOLIO_STORE_MISMATCH");
                require("WITHIN_SIMULATED_CEILING_NOT_APPROVED".equals(row.path("fundingCompatibility").textValue())
                        && cost <= allocation && integer(row.path("nativeProposalMaxCostCents"), cost)
                        && integer(row.path("nativeDiscountUnitCents"), unit), STORE_BUDGET);
            }
            total += allocation;
        }
        require(shops.contains(shop) && total <= ceiling
                && integer(portfolio.path("totalCandidateAllocationCents"), total)
                && integer(portfolio.path("unallocatedBudgetCents"), ceiling - total), PORTFOLIO_BUDGET);
        return ceiling;
    }

    private static void checkEvidence(JsonNode proposal, JsonNode snapshot, JsonNode draft, String shop) {
        JsonNode analysis = snapshot.path("analysisResult");
        JsonNode evidence = snapshot.path("evidencePackage");
        JsonNode request = snapshot.path("workflowRequest");
        JsonNode input = request.path("metricsInput");
        JsonNode source = analysis.path("sourceMetadata");
        JsonNode metrics = analysis.path("businessMetrics");
        String dataset = proposal.path("datasetHash").asText("");
        require(dataset.matches("[a-f0-9]{64}") && DATASET_VERSION.equals(source.path("fixtureVersion").textValue())
                && dataset.equals(source.path("datasetHash").textValue())
                && dataset.equals(metrics.path("datasetHash").textValue())
                && source.equals(input.path("sourceMetadata"))
                && "SYNTHETIC".equals(source.path("sourceType").textValue())
                && "ISOLATED".equals(source.path("environment").textValue())
                && SIMULATION.equals(source.path("scope").textValue()), "MARKETING_DATASET_BINDING_MISMATCH");
        require(shop.equals(evidence.path("shopId").textValue()) && shop.equals(request.path("shopId").textValue())
                && shop.equals(input.path("shopId").textValue()) && shop.equals(input.path("metricShopId").textValue())
                && shop.equals(metrics.path("shopId").textValue()) && shop.equals(source.path("shopId").textValue()), EVIDENCE);

        // The authored WP9 source graph publishes only the traffic PV fact for this fixture.
        JsonNode fact = evidence.at("/facts/0");
        JsonNode proof = evidence.at("/proofs/0");
        JsonNode projected = analysis.at("/metrics/pv");
        JsonNode raw = input.at("/metrics/pv");
        String reference = projected.path("evidenceRef").asText("");
        String fixture = snapshot.path("fixtureId").asText("");
        JsonNode analysisProof = analysis.path("proofs").path(reference);
        require("fixture-wp9-synthetic.v1".equals(fixture) && fixture.equals(analysisProof.path("fixtureId").textValue())
                && shop.equals(analysisProof.path("shopId").textValue()) && "pv".equals(analysisProof.path("metric").textValue())
                && "SUCCEEDED".equals(evidence.path("analysisStatus").textValue()) && reference.matches("[a-f0-9]{64}")
                && complete(fact) && complete(proof) && complete(projected) && complete(analysisProof)
                && evidence.path("facts").size() == 1 && evidence.path("proofs").size() == 1
                && "traffic.pv".equals(fact.path("metricId").textValue())
                && fact.path("value").isIntegralNumber() && fact.path("value").equals(projected.path("current"))
                && raw.path("current").equals(projected.path("current")) && raw.path("previous").equals(projected.path("previous"))
                && reference.equals(fact.path("evidenceRef").textValue()) && reference.equals(proof.path("ref").textValue())
                && singleton(proof.path("metricIds"), "traffic.pv") && singleton(draft.path("factMetricIds"), "traffic.pv")
                && singleton(draft.path("evidenceRefs"), reference), EVIDENCE);
        ObjectNode proofInput = MerchantLedger.JSON.createObjectNode()
                .put("fixtureId", fixture).put("shopId", shop).put("metric", "pv")
                .put("coverage", input.path("coverage").textValue());
        proofInput.putArray("currentWindow").add(input.path("currentFrom")).add(input.path("currentTo"));
        proofInput.putArray("previousWindow").add(input.path("previousFrom")).add(input.path("previousTo"));
        proofInput.set("values", raw);
        require(reference.equals(canonicalHash(proofInput)), EVIDENCE);

        require(evidence.isObject(), EVIDENCE);
        ObjectNode unsignedEvidence = (ObjectNode) evidence.deepCopy();
        String evidenceDigest = unsignedEvidence.path("evidenceDigest").asText("");
        unsignedEvidence.remove("evidenceDigest");
        JsonNode output = snapshot.path("workflowOutput");
        require(evidenceDigest.equals(snapshot.path("evidenceDigest").textValue())
                && canonicalHash(analysis.path("proofs")).equals(snapshot.path("workflowEvidenceDigest").textValue())
                && canonicalHash(draft).equals(snapshot.path("draftDigest").textValue())
                && canonicalHash(request).equals(snapshot.path("requestHash").textValue())
                && canonicalHash(output).equals(snapshot.path("stateDigest").textValue())
                && output.path("draft").equals(draft) && output.path("analysis").equals(analysis)
                && evidenceDigest.equals(canonicalHash(unsignedEvidence)), EVIDENCE);
        require(canonicalHash(snapshot).equals(proposal.path("snapshotHash").textValue()), "MARKETING_SNAPSHOT_HASH_MISMATCH");
        require(canonicalHash(metrics).equals(proposal.path("metricsHash").textValue()), "MARKETING_METRICS_HASH_MISMATCH");
        JsonNode evaluation = proposal.path("qualityEvaluation");
        require(shop.equals(evaluation.path("shop_id").textValue())
                && snapshot.path("proposalId").equals(evaluation.path("proposal_id"))
                && evidenceDigest.equals(evaluation.path("evidence_digest").textValue())
                && proposal.path("snapshotHash").equals(evaluation.path("proposal_content_hash"))
                && "NOT_VERIFIED".equals(evaluation.path("result_status").textValue()), EVIDENCE);
    }

    private static boolean singleton(JsonNode node, String expected) {
        return node.isArray() && node.size() == 1 && expected.equals(node.path(0).textValue());
    }

    private static boolean complete(JsonNode node) {
        return "COMPLETE".equals(node.path("coverage").textValue());
    }

    private static boolean safe(JsonNode node, String approvalFlag) {
        return isFalse(node.path(approvalFlag)) && isFalse(node.path("executionAllowed")) && isFalse(node.path("configurationCreated"));
    }

    private static boolean isFalse(JsonNode node) {
        return node.isBoolean() && !node.booleanValue();
    }

    private static boolean isTrue(JsonNode node) {
        return node.isBoolean() && node.booleanValue();
    }

    private static long amount(JsonNode node, String code) {
        require(node.isIntegralNumber() && node.canConvertToLong() && node.longValue() >= 0
                && node.longValue() <= MAX_MONEY, code);
        return node.longValue();
    }

    private static boolean integer(JsonNode value, long expected) {
        return value.isIntegralNumber() && value.canConvertToLong() && value.longValue() == expected;
    }

    private static String canonicalHash(JsonNode value) {
        return MerchantLedger.hex(MerchantLedger.hash(MerchantLedger.bytes(canonical(value))));
    }

    private static Object canonical(JsonNode value) {
        if (value.isObject()) {
            TreeMap<String, Object> sorted = new TreeMap<>();
            value.fields().forEachRemaining(entry -> sorted.put(entry.getKey(), canonical(entry.getValue())));
            return sorted;
        }
        if (value.isArray()) {
            List<Object> entries = new ArrayList<>(value.size());
            value.forEach(item -> entries.add(canonical(item)));
            return entries;
        }
        return value;
    }

    private static void require(boolean condition, String error) {
        if (!condition) throw new CommonException(error, 422);
    }
}
