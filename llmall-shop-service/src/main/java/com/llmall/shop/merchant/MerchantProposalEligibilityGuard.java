package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.llmall.common.exception.CommonException;

import java.util.Set;

/** Restricts persistence and OWNER execution to the first-published signal receipt. */
final class MerchantProposalEligibilityGuard {
    private static final Set<String> WITHHELD = Set.of(
            "REVIEW_REQUIRED", "NO_PROPOSAL", "COLLECT_EVIDENCE", "DATA_REPAIR");

    private MerchantProposalEligibilityGuard() {}

    static void beforePersistence(JsonNode plan, JsonNode source) {
        for (JsonNode row : plan.path("proposals")) {
            JsonNode guard = binding(row);
            require(row.path("sourceTaskId").equals(source.path("taskId"))
                    && row.path("sourceRunId").equals(source.path("runId"))
                    && row.path("sourceReportHash").equals(source.path("reportHash"))
                    && row.path("checkpointId").equals(source.path("checkpointId"))
                    && row.path("datasetHash").equals(source.path("datasetHash"))
                    && row.path("generationId").equals(source.path("generationId"))
                    && row.path("fence").equals(source.path("fence")));
            if ("WAITING_APPROVAL".equals(row.path("status").asText())) {
                beforeOwnerAction(row);
            }
            if (WITHHELD.contains(guard.path("decision").asText())) {
                var amount = row.at("/budget/candidateAllocationCents");
                require(guard.path("eligible").isBoolean() && !guard.path("eligible").booleanValue()
                        && amount.isIntegralNumber() && amount.asLong() == 0);
            }
        }
    }

    static void beforeOwnerAction(JsonNode row) {
        JsonNode guard = binding(row);
        require(guard.path("eligible").isBoolean() && guard.path("eligible").booleanValue()
                && "WAITING_APPROVAL".equals(guard.path("decision").textValue())
                && "WAITING_APPROVAL".equals(row.path("status").textValue())
                && row.at("/businessSignals/signals").isArray()
                && row.at("/businessSignals/signals").isEmpty()
                && row.at("/businessSignals/openRisks").isArray()
                && row.at("/businessSignals/openRisks").isEmpty()
                && "COMPLETE".equals(row.at("/businessSignals/dataStatus").textValue()));
    }

    private static JsonNode binding(JsonNode row) {
        JsonNode guard = row.path("eligibilityGuard");
        JsonNode signals = row.path("businessSignals");
        JsonNode stored = signals.path("binding");
        require("proposal-eligibility-contract.v1".equals(guard.path("contractVersion").textValue())
                && "business-signal-contract.v1".equals(guard.path("signalVersion").textValue())
                && guard.path("signalVersion").equals(stored.path("contractVersion"))
                && digest(guard.path("signalPublicationHash"))
                && digest(guard.path("signalSetHash"))
                && guard.path("signalSetHash").equals(signals.path("signalSetHash")));
        require(matches(guard, row, "shopId", "shopId") && matches(guard, stored, "shopId", "shopId")
                && matches(guard, row, "sourceTaskId", "sourceTaskId")
                && matches(guard, stored, "sourceTaskId", "taskId")
                && matches(guard, row, "sourceRunId", "sourceRunId")
                && matches(guard, stored, "sourceRunId", "runId")
                && matches(guard, row, "generationId", "generationId")
                && matches(guard, stored, "generationId", "generationId")
                && matches(guard, row, "fence", "fence") && matches(guard, stored, "fence", "fence")
                && digest(guard.path("datasetHash"))
                && matches(guard, row, "datasetHash", "datasetHash")
                && matches(guard, stored, "datasetHash", "datasetHash")
                && digest(guard.path("reportHash"))
                && matches(guard, row, "reportHash", "sourceReportHash")
                && matches(guard, row, "checkpointId", "checkpointId"));
        return guard;
    }

    private static boolean matches(JsonNode guard, JsonNode source, String guardField, String sourceField) {
        JsonNode value = guard.path(guardField);
        return (value.isTextual() && !value.textValue().isBlank() || value.isIntegralNumber())
                && value.equals(source.path(sourceField));
    }

    private static boolean digest(JsonNode value) {
        return value.isTextual() && value.textValue().matches("[a-f0-9]{64}");
    }

    private static void require(boolean allowed) {
        if (!allowed) throw new CommonException("PROPOSAL_SIGNAL_ELIGIBILITY_REJECTED", 422);
    }
}
