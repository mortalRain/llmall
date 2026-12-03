package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.llmall.common.exception.CommonException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfSystemProperty;

import java.io.IOException;
import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.TreeMap;

import static org.junit.jupiter.api.Assertions.assertEquals;

@EnabledIfSystemProperty(named = "wp54ForecastInputs", matches = ".+")
class MerchantMarketingForecastParityTest {
    @Test
    void recordsBothOutcomesForIdenticalForecastInputs() throws IOException {
        List<JsonNode> inputs = new ArrayList<>();
        MerchantLedger.JSON.readTree(Path.of(System.getProperty("wp54ForecastInputs")).toFile()).forEach(inputs::add);
        if (Boolean.getBoolean("wp54Reverse")) {
            Collections.reverse(inputs);
        }
        ArrayNode results = MerchantLedger.JSON.createArrayNode();
        for (JsonNode input : inputs) {
            JsonNode proposal = input.path("proposal");
            JsonNode portfolio = input.path("portfolio");
            ObjectNode pair = MerchantLedger.JSON.createObjectNode();
            pair.set("proposal", proposal);
            pair.set("portfolio", portfolio);
            assertEquals(input.path("proposalHash").textValue(), digest(proposal));
            assertEquals(input.path("inputHash").textValue(), digest(pair));
            ObjectNode result = results.addObject();
            for (String field : List.of("caseId", "fixtureVersion", "contractVersion", "proposalHash", "inputHash")) {
                result.set(field, input.path(field));
            }
            result.put("testTimestamp", Instant.now().toString());
            try {
                MerchantMarketingRules.check(proposal, portfolio, Instant.parse("2026-11-27T00:00:00Z"));
                result.put("javaDecision", "ACCEPT").put("javaReason", "JAVA_DECISION_PASS");
            } catch (CommonException error) {
                assertEquals(422, error.getCode());
                result.put("javaDecision", "REJECT").put("javaReason", error.getMessage());
            }
        }
        assertEquals(inputs.size(), results.size());
        MerchantLedger.JSON.writeValue(Path.of(System.getProperty("wp54ForecastResults")).toFile(), results);
    }

    private static String digest(JsonNode node) {
        return MerchantLedger.hex(MerchantLedger.hash(MerchantLedger.bytes(canonical(node))));
    }

    private static Object canonical(JsonNode node) {
        if (node.isObject()) {
            TreeMap<String, Object> keys = new TreeMap<>();
            node.fields().forEachRemaining(entry -> keys.put(entry.getKey(), canonical(entry.getValue())));
            return keys;
        }
        if (node.isArray()) {
            List<Object> values = new ArrayList<>();
            node.forEach(value -> values.add(canonical(value)));
            return values;
        }
        return node;
    }
}
