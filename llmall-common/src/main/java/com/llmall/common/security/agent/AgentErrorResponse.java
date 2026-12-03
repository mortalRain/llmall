package com.llmall.common.security.agent;

import java.util.*;

/** Explicit B0.6 five-field wire error; no global exception advice changes. */
public final class AgentErrorResponse {
    private final String code,message,requestId,source;
    private final boolean retryable;
    public AgentErrorResponse(AgentSecurityException error,String requestId,String source){
        if(!Set.of("gateway","shop","trade","promotion","content","agent").contains(source))throw new IllegalArgumentException("Unknown Agent error source");
        this.code=error.getCode();this.message="Agent request rejected";
        this.requestId=requestId!=null&&requestId.matches("[A-Za-z0-9._-]{1,100}")?requestId:UUID.randomUUID().toString();
        this.source=source;this.retryable=false;
    }
    public String getCode(){return code;} public String getMessage(){return message;}
    public String getRequestId(){return requestId;} public String getSource(){return source;}
    public boolean isRetryable(){return retryable;}
}
