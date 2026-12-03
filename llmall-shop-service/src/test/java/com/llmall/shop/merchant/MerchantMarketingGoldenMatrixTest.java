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

@EnabledIfSystemProperty(named = "wp54B2MatrixInputs", matches = ".+")
class MerchantMarketingGoldenMatrixTest {
    private static final List<String> BINDING = List.of("caseId", "category", "fixtureVersion",
            "contractVersion", "proposalHash", "inputHash");
    private static final Instant TEST_CLOCK = Instant.parse("2026-11-27T00:00:00Z");

    @Test
    void comparesIdenticalInputsAgainstSealedWp9() throws IOException {
        List<JsonNode> inputs = new ArrayList<>();
        read("wp54B2MatrixInputs").forEach(inputs::add);
        JsonNode oracle = read("wp54B2MatrixOracle");
        boolean reverse = Boolean.getBoolean("wp54B2MatrixReverse");
        assertEquals(reverse, oracle.required("reverse").booleanValue());
        if (reverse) Collections.reverse(inputs);
        JsonNode expectedRows = oracle.required("cases");
        assertEquals(inputs.size(), expectedRows.size());
        ObjectNode execution = MerchantLedger.JSON.createObjectNode().put("processId", ProcessHandle.current().pid())
                .put("reverse", reverse);
        ArrayNode cases = execution.putArray("cases");
        try {
            for (int index = 0; index < inputs.size(); index++) {
                JsonNode input = inputs.get(index);
                JsonNode expected = expectedRows.get(index);
                JsonNode proposal = input.required("proposal");
                JsonNode portfolio = input.required("portfolio");
                String caseId = input.required("caseId").textValue();
                ObjectNode pair = MerchantLedger.JSON.createObjectNode();
                pair.set("proposal", proposal);
                pair.set("portfolio", portfolio);
                assertEquals(input.required("proposalHash").textValue(), digest(proposal), caseId);
                assertEquals(input.required("inputHash").textValue(), digest(pair), caseId);
                ObjectNode row = cases.addObject();
                for (String field : BINDING) {
                    assertEquals(input.required(field), expected.required(field), caseId + " " + field);
                    row.set(field, input.required(field));
                }
                row.put("testTimestamp", Instant.now().toString());
                try {
                    MerchantMarketingRules.check(proposal, portfolio, TEST_CLOCK);
                    row.put("javaDecision", "ACCEPT").put("javaReason", "JAVA_DECISION_PASS");
                } catch (CommonException error) {
                    assertEquals(422, error.getCode());
                    row.put("javaDecision", "REJECT").put("javaReason", error.getMessage());
                }
                assertEquals(input.required("proposalHash").textValue(), digest(proposal), caseId + " input mutated");
                assertEquals(expected.required("pythonDecision").textValue(),
                        row.required("javaDecision").textValue(), caseId);
                assertEquals(expected.required("expectedJavaReason").textValue(),
                        row.required("javaReason").textValue(), caseId);
            }
        } finally {
            MerchantLedger.JSON.writeValue(Path.of(System.getProperty("wp54B2MatrixResults")).toFile(), execution);
        }
    }

    private static JsonNode read(String property) throws IOException {
        return MerchantLedger.JSON.readTree(Path.of(System.getProperty(property)).toFile());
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
