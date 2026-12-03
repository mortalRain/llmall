package com.llmall.common.security.agent;

/** Deliberately contains no cause, token, input value or infrastructure message. */
public final class AgentSecurityException extends RuntimeException {
    private final String code;
    private final int status;
    public AgentSecurityException(int status, String code) {
        super("Agent request rejected");
        if(!AgentErrorCodes.matches(code,status))throw new IllegalArgumentException("Unknown Agent error mapping");
        this.status=status;this.code=code;
    }
    public String getCode(){return code;}
    public int getStatus(){return status;}
    public static AgentSecurityException invalid(){return new AgentSecurityException(401,"INVALID_AGENT_CONTEXT");}
    public static AgentSecurityException unavailable(){return new AgentSecurityException(503,"AUTH_STATE_UNAVAILABLE");}
}
