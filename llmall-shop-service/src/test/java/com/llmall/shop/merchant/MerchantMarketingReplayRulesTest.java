package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfSystemProperty;

import java.nio.file.Path;
import java.util.zip.GZIPInputStream;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;

class MerchantMarketingReplayRulesTest {
    @Test
    void isolatesReplayShopAndKeepsWp9DraftAndBudget() throws Exception {
        JsonNode fixture;
        try (var input=new GZIPInputStream(getClass().getResourceAsStream("/merchant-marketing-wp53-golden.json.gz"))) {
            fixture=MerchantLedger.JSON.readTree(input);
        }
        ObjectNode plan=MerchantLedger.JSON.createObjectNode().put("marketingModelMode","REPLAY");
        plan.set("budget",fixture.required("budget").deepCopy());
        var rows=plan.putArray("proposals");
        ObjectNode first=fixture.at("/proposals/0").deepCopy();
        ObjectNode second=fixture.at("/proposals/1").deepCopy();
        rows.add(first).add(second);
        JsonNode snapshot=first.required("snapshot").deepCopy();
        addReplay(first,first);
        addReplay(second,first);

        MerchantMarketingReplayRules.review(plan,"REPLAY");

        assertEquals("PASS",first.path("javaModelValidationStatus").asText());
        assertEquals("WAITING_APPROVAL",first.path("status").asText());
        assertEquals(snapshot,first.required("snapshot"));
        assertEquals(fixture.required("budget"),plan.required("budget"));
        assertEquals("NO_PROPOSAL",second.path("status").asText());
        assertEquals("MODEL_JAVA_REJECTED",second.at("/modelDecision/status").asText());
        assertFalse(second.path("modelDecision").has("proposal"));
    }

    @Test
    @EnabledIfSystemProperty(named="wp54C1Inputs",matches=".+")
    void reviewsEveryRecordedOfflinePlan() throws Exception {
        var inputs=MerchantLedger.JSON.readTree(Path.of(System.getProperty("wp54C1Inputs")).toFile());
        var results=MerchantLedger.JSON.createArrayNode();
        for(JsonNode item:inputs){
            JsonNode plan=item.required("plan").deepCopy();
            var result=results.addObject().put("caseId",item.path("caseId").asText());
            var shops=result.putArray("stores");
            if(plan.path("proposals").isEmpty() || !plan.has("marketingModelMode")){
                result.put("status","NOT_APPLICABLE");
                continue;
            }
            MerchantMarketingReplayRules.review(plan,"REPLAY");
            for(JsonNode row:plan.required("proposals")){
                var shop=shops.addObject().put("shopId",row.path("shopId").asText())
                        .put("proposalStatus",row.path("status").asText())
                        .put("modelStatus",row.at("/modelDecision/status").asText())
                        .put("javaStatus",row.path("javaModelValidationStatus").asText("NOT_APPLICABLE"));
                if(row.at("/modelDecision/reason").isTextual())
                    shop.put("reason",row.at("/modelDecision/reason").asText());
                if("WAITING_APPROVAL".equals(row.path("status").asText()))
                    assertEquals("PASS",row.path("javaModelValidationStatus").asText(),item.path("caseId").asText());
            }
        }
        assertEquals(inputs.size(),results.size());
        MerchantLedger.JSON.writeValue(Path.of(System.getProperty("wp54C1JavaResults")).toFile(),results);
    }

    private static void addReplay(ObjectNode target,ObjectNode source) {
        ObjectNode decision=target.putObject("modelDecision").put("status","MODEL_REPLAYED").put("provenance","REPLAY");
        ObjectNode advice=decision.putObject("proposal")
                .put("shopId",source.path("shopId").asText())
                .put("selectedStrategyType","STOCK_LIMITED_VOUCHER_PLAN")
                .put("diagnosisSummary","STABLE_OPERATIONS").put("rationale","REVIEW_PUBLISHED_TRAFFIC")
                .put("uncertainty","NO_CAUSAL_OR_PROFIT_PROOF");
        advice.set("expectedEffect",source.at("/snapshot/marketingProposal/expectedEffect"));
        advice.putArray("evidenceRefs").add(source.at("/snapshot/evidencePackage/proofs/0/ref").asText());
        advice.putArray("riskAnalysis").add("NO_REAL_COLLECTION_TIME");
        advice.putArray("assumptions").add("SYNTHETIC_ONLY");
        advice.putArray("recommendedActions").add("REVIEW_TRAFFIC");
    }
}
