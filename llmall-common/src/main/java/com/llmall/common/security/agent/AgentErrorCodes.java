package com.llmall.common.security.agent;

import java.util.*;

/** Exact error-code mapping for agent-analysis.b06.v1. */
public final class AgentErrorCodes {
    private AgentErrorCodes(){}
    private static final Map<String,Integer> HTTP=Map.ofEntries(
        Map.entry("INVALID_ARGUMENT",400),
        Map.entry("RANGE_TOO_LARGE",400),
        Map.entry("PROTOCOL_MISMATCH",400),
        Map.entry("INVALID_AGENT_CONTEXT",401),
        Map.entry("AUTH_EXPIRED",401),
        Map.entry("AGENT_CALLER_DENIED",403),
        Map.entry("SCOPE_DENIED",403),
        Map.entry("SHOP_NOT_ACCESSIBLE",404),
        Map.entry("TASK_NOT_ACCESSIBLE",404),
        Map.entry("SNAPSHOT_CONFLICT",409),
        Map.entry("REPORT_NOT_READY",409),
        Map.entry("TASK_STATE_CONFLICT",409),
        Map.entry("IDEMPOTENCY_CONFLICT",409),
        Map.entry("CHECKPOINT_CONFLICT",409),
        Map.entry("METRIC_OVERFLOW",422),
        Map.entry("SOURCE_DATA_INVALID",422),
        Map.entry("SCHEMA_VALIDATION_FAILED",422),
        Map.entry("BUDGET_EXCEEDED",429),
        Map.entry("RATE_LIMITED",429),
        Map.entry("INTERNAL_ERROR",500),
        Map.entry("CHECKPOINT_RECOVERY_FAILED",500),
        Map.entry("UPSTREAM_BAD_RESPONSE",502),
        Map.entry("MODEL_FAILED",502),
        Map.entry("TOOL_FAILED",502),
        Map.entry("SOURCE_UNAVAILABLE",503),
        Map.entry("AUTH_STATE_UNAVAILABLE",503),
        Map.entry("SOURCE_TIMEOUT",504)
    );
    public static boolean matches(String code,int status){return Objects.equals(HTTP.get(code),status);}
}
