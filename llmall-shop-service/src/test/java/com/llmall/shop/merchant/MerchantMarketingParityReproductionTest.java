package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.llmall.common.exception.CommonException;
import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Map;
import java.util.TreeMap;
import java.util.zip.GZIPInputStream;

import static org.junit.jupiter.api.Assertions.assertEquals;

class MerchantMarketingParityReproductionTest {
    @Test
    void comparesSameSyntheticDecisionWithSealedPython() throws Exception {
        String supplied = System.getProperty("wp54ParityCase");
        try (var fixture = supplied == null
                ? new GZIPInputStream(getClass().getResourceAsStream("/merchant-marketing-wp54-inverted.json.gz"))
                : Files.newInputStream(Path.of(supplied))) {
            verifyWitness(MerchantLedger.JSON.readTree(fixture));
        }
    }

    @Test
    void rejectsOriginalDuplicateRiskWitnessWithSealedPythonReason() throws Exception {
        try (var fixture = new GZIPInputStream(getClass()
                .getResourceAsStream("/merchant-marketing-wp54-duplicate-risk.json.gz"))) {
            verifyWitness(MerchantLedger.JSON.readTree(fixture));
        }
    }

    private static void verifyWitness(JsonNode witness) {
        JsonNode proposal = witness.required("proposal");
        JsonNode portfolio = witness.required("portfolio");
        String proposalHash = hash(canonical(proposal));
        String inputHash = hash(canonical(MerchantLedger.JSON.valueToTree(
                Map.of("proposal", proposal, "portfolio", portfolio))));
        assertEquals(witness.required("proposalHash").textValue(), proposalHash);
        if (witness.has("inputHash")) {
            assertEquals(witness.required("inputHash").textValue(), inputHash);
        }
        String decision;
        String reason;
        try {
            MerchantMarketingRules.check(proposal, portfolio,
                    Instant.parse("2026-11-27T00:00:00Z"));
            decision = "ACCEPT";
            reason = "JAVA_DECISION_PASS";
        } catch (CommonException error) {
            decision = "REJECT";
            reason = error.getMessage();
        }
        System.out.printf("WP54 parity case=%s proposalHash=%s inputHash=%s python=%s/%s java=%s/%s%n",
                witness.path("case").asText(), proposalHash, inputHash,
                witness.at("/python/decision").asText(), witness.at("/python/reason").asText(), decision, reason);
        assertEquals(witness.at("/python/decision").textValue(), decision);
        assertEquals(witness.at("/python/reason").textValue(), reason);
    }

    private static String hash(Object value) {
        return MerchantLedger.hex(MerchantLedger.hash(MerchantLedger.bytes(value)));
    }

    private static Object canonical(JsonNode value) {
        if (value.isObject()) {
            Map<String, Object> sorted = new TreeMap<>();
            value.fields().forEachRemaining(entry -> sorted.put(entry.getKey(), canonical(entry.getValue())));
            return sorted;
        }
        if (value.isArray()) {
            var entries = new ArrayList<>(value.size());
            value.forEach(entry -> entries.add(canonical(entry)));
            return entries;
        }
        return value;
    }
}
