package com.llmall.common.security.agent;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;

public final class AgentReadOnlyAccessPolicy {
    public interface ShopAuthorizer { String requireRole(AgentOperatorContext context); }
    private final AgentDelegationVerifier verifier;
    private final AgentSessionCheck sessions;
    private final AgentDeadlineExecutor executor;
    private final String profile;
    public String getProfile(){return profile;}
    private final ShopAuthorizer shops;
    private final Map<String,String> tokens;
    public AgentReadOnlyAccessPolicy(AgentDelegationVerifier verifier,AgentSessionCheck sessions,ShopAuthorizer shops,Map<String,String> tokens){
        this(verifier,sessions,shops,tokens,null);
    }
    public AgentReadOnlyAccessPolicy(AgentDelegationVerifier verifier,AgentSessionCheck sessions,ShopAuthorizer shops,Map<String,String> tokens,AgentDeadlineExecutor executor){
        this.executor=executor;this.profile=executor==null?AgentProtocol.PROFILE:AgentProtocol.F06_PROFILE;
        this.verifier=Objects.requireNonNull(verifier);this.sessions=Objects.requireNonNull(sessions);this.shops=Objects.requireNonNull(shops);
        if(tokens==null||tokens.isEmpty())throw new IllegalArgumentException("Dedicated Agent caller credentials required");
        tokens.forEach((caller,token)->{if(!Set.of(AgentProtocol.CALLER,"trade-analysis-reader").contains(caller)||token==null||!token.matches("[A-Za-z0-9_-]{32,256}"))throw new IllegalArgumentException("Invalid Agent caller credential");});
        if(new HashSet<>(tokens.values()).size()!=tokens.size())throw new IllegalArgumentException("Agent caller credentials must be distinct");
        this.tokens=Map.copyOf(tokens);
    }
    public AgentOperatorContext require(Map<String,List<String>> raw,String method,String path,String shopId){
        return authorize(raw,method,path,shopId).getContext();
    }
    public static final class Access {
        private final AgentOperatorContext context;private final String role;
        private final String callerId,requestId,traceId,toolCallId;
        private Access(AgentOperatorContext c,String role,String caller,Map<String,String> headers){
            this.context=c;this.role=role;this.callerId=caller;this.requestId=headers.get("x-request-id");this.traceId=headers.get("x-trace-id");this.toolCallId=headers.get("x-tool-call-id");
        }
        public void checkDeadline(){if(context.getDeadline()!=null)context.getDeadline().check();}
        public AgentOperatorContext getContext(){checkDeadline();return context;} public String getRole(){checkDeadline();return role;}
        public String getCallerId(){return callerId;} public String getRequestId(){return requestId;}
        public String getTraceId(){return traceId;} public String getToolCallId(){return toolCallId;}
        public Map<String,String> auditFields(){checkDeadline();return Map.of("callerId",callerId,"operatorId",context.getOperatorId(),"shopId",context.getShopId(),"requestId",requestId,"traceId",traceId,"toolCallId",toolCallId,"decision","ALLOW");}
    }
    public Access authorize(Map<String,List<String>> raw,String method,String path,String shopId){
        Map<String,String> h=AgentProtocol.headers(raw,profile);
        String requiredScope=AgentProtocol.scope(method,path,shopId);
        String supplied=h.get(AgentProtocol.SERVICE),caller=null;
        if(supplied!=null&&supplied.length()<=256)for(Map.Entry<String,String> entry:tokens.entrySet()){
            if(MessageDigest.isEqual(entry.getValue().getBytes(StandardCharsets.UTF_8),supplied.getBytes(StandardCharsets.UTF_8)))caller=entry.getKey();
        }
        if(caller==null||("trade-analysis-reader".equals(caller)&&!"shop.analysis.read".equals(requiredScope)))throw new AgentSecurityException(403,"AGENT_CALLER_DENIED");
        AgentOperatorContext c=verifier.verify(h.get(AgentProtocol.CONTEXT),shopId,requiredScope);
        String role;
        try {
            if(executor==null){sessions.requireCurrent(c);role=shops.requireRole(c);}
            else {if(c.getDeadline()==null)throw AgentSecurityException.invalid();role=executor.call(c.getDeadline(),()->{sessions.requireCurrent(c);c.getDeadline().check();return shops.requireRole(c);});}
        }
        catch(AgentSecurityException denied){throw denied;}
        catch(RuntimeException dependencyFailure){throw AgentSecurityException.unavailable();}
        if(c.getDeadline()!=null)c.getDeadline().check();
        if(role==null||!Set.of("OWNER","MANAGER").contains(role))throw new AgentSecurityException(404,"SHOP_NOT_ACCESSIBLE");
        Access access=new Access(c,role,caller,h);
        access.checkDeadline();
        return access;
    }
}
