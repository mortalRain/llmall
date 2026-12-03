package com.llmall.common.security.agent;

@FunctionalInterface
public interface AgentSessionCheck { void requireCurrent(AgentOperatorContext context); }
