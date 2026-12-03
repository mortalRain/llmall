package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.llmall.common.exception.CommonException;

import java.util.HashSet;
import java.util.Set;

/** Applies the existing decision rules before admitting an offline recommendation. */
final class MerchantMarketingReplayRules {
    private static final Set<String> ADVICE_FIELDS=Set.of("shopId","selectedStrategyType","diagnosisSummary","rationale",
            "evidenceRefs","expectedEffect","riskAnalysis","assumptions","recommendedActions","uncertainty");

    private MerchantMarketingReplayRules() {}

    static void review(JsonNode plan,String expectedMode) {
        String actualMode=plan.path("marketingModelMode").asText("DISABLED");
        require(expectedMode.equals(actualMode),"MARKETING_MODEL_MODE_MISMATCH");
        if(!"REPLAY".equals(actualMode))return;
        for(JsonNode row:plan.path("proposals")){
            if(!"WAITING_APPROVAL".equals(row.path("status").asText()))continue;
            ObjectNode proposal=(ObjectNode)row;
            try {
                require(proposal.has("modelDecision"),"MARKETING_REPLAY_REQUIRED");
                check(proposal,plan.path("budget"));
                proposal.put("javaModelValidationStatus","PASS");
            } catch(CommonException denied) {
                proposal.put("status","NO_PROPOSAL").put("javaModelValidationStatus","REJECTED");
                JsonNode supplied=proposal.path("modelDecision");
                ObjectNode decision=supplied instanceof ObjectNode ? (ObjectNode)supplied : proposal.putObject("modelDecision");
                decision.remove("proposal");
                decision.put("status","MODEL_JAVA_REJECTED").put("reason",denied.getMessage()).put("provenance","REPLAY");
            }
        }
    }

    static ObjectNode check(JsonNode proposal,JsonNode budget) {
        if(proposal.has("modelDecision")){
            JsonNode decision=proposal.path("modelDecision");
            JsonNode advice=decision.path("proposal");
            require("MODEL_REPLAYED".equals(decision.path("status").asText())
                    && "REPLAY".equals(decision.path("provenance").asText())
                    && advice.isObject() && advice.size()==ADVICE_FIELDS.size(),
                    "MARKETING_REPLAY_REQUIRED");
            advice.fieldNames().forEachRemaining(key->require(ADVICE_FIELDS.contains(key),"MARKETING_REPLAY_SCHEMA"));
            String shop=proposal.path("shopId").asText();
            require(shop.equals(advice.path("shopId").textValue()),"MARKETING_REPLAY_SHOP_MISMATCH");
            require(proposal.at("/strategy/selectedStrategyType").equals(advice.path("selectedStrategyType")),
                    "MARKETING_REPLAY_STRATEGY_MISMATCH");
            JsonNode effect=advice.path("expectedEffect");
            require(effect.equals(proposal.at("/snapshot/marketingProposal/expectedEffect"))
                    && effect.path("low").isNull() && effect.path("high").isNull(),
                    "MARKETING_REPLAY_EFFECT_MISMATCH");
            require("NO_CAUSAL_OR_PROFIT_PROOF".equals(advice.path("uncertainty").textValue()),
                    "MARKETING_REPLAY_UNCERTAINTY_REQUIRED");
            require(code(advice.path("diagnosisSummary")) && code(advice.path("rationale")),"MARKETING_REPLAY_SCHEMA");
            for(String field: Set.of("riskAnalysis","assumptions","recommendedActions")) {
                JsonNode values=advice.path(field);
                Set<String> seen=new HashSet<>();
                require(values.isArray() && values.size()>0 && values.size()<=8,"MARKETING_REPLAY_SCHEMA");
                for(JsonNode value:values) require(code(value) && seen.add(value.textValue()),"DUPLICATE_OR_INVALID_POLICY_CODE");
            }
            checkEvidence(proposal,advice,shop);
        } else {
            require(!proposal.has("javaModelValidationStatus"),"MARKETING_REPLAY_REQUIRED");
        }
        return MerchantMarketingRules.check(proposal,budget);
    }

    private static boolean code(JsonNode value) {
        return value.isTextual() && value.textValue().matches("[A-Z][A-Z0-9_]{1,79}");
    }

    private static void checkEvidence(JsonNode proposal,JsonNode advice,String shop) {
        JsonNode references=advice.path("evidenceRefs");
        Set<String> seen=new HashSet<>();
        require(references.isArray() && references.size()>0 && references.size()<=8,"MARKETING_REPLAY_EVIDENCE");
        for(JsonNode ref:references){
            String value=ref.asText();
            require(ref.isTextual() && value.matches("[a-f0-9]{64}") && seen.add(value),"MARKETING_REPLAY_EVIDENCE");
            JsonNode metricProof=proposal.at("/metrics/proofs").path(value);
            JsonNode publishedProof=proposal.at("/snapshot/analysisResult/proofs").path(value);
            require(shop.equals(metricProof.path("shopId").textValue())
                    || shop.equals(publishedProof.path("shopId").textValue()),"MARKETING_REPLAY_EVIDENCE");
        }
    }

    private static void require(boolean condition,String code) {
        if(!condition)throw new CommonException(code,422);
    }
}
