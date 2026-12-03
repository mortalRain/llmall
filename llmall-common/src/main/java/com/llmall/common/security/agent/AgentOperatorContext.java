package com.llmall.common.security.agent;

import java.util.*;

/** Verified actor data, never a replacement for current session and shop authorization. */
public final class AgentOperatorContext {
    private AgentDeadline deadline;
    public AgentDeadline getDeadline(){return deadline;}
    AgentOperatorContext withDeadline(AgentDeadline value){this.deadline=Objects.requireNonNull(value);return this;}
    private final String operatorId,shopId,sessionJti,delegationId;
    private final Set<String> scopes;
    private final long sessionIatMs,sessionExp,expiresAt;
    AgentOperatorContext(String user,String shop,String session,String jti,Set<String> scopes,long iat,long sessionExp,long exp){
        this.operatorId=user;this.shopId=shop;this.sessionJti=session;this.delegationId=jti;this.scopes=Set.copyOf(scopes);this.sessionIatMs=iat;this.sessionExp=sessionExp;this.expiresAt=exp;
    }
    public String getOperatorId(){return operatorId;}
    public String getShopId(){return shopId;}
    public String getSessionJti(){return sessionJti;}
    public String getDelegationId(){return delegationId;}
    public Set<String> getScopes(){return scopes;}
    public long getSessionIatMs(){return sessionIatMs;}
    public long getSessionExp(){return sessionExp;}
    public long getExpiresAt(){return expiresAt;}
    @Override public String toString(){return "AgentOperatorContext[redacted]";}
}
