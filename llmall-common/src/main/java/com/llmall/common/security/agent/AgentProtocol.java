package com.llmall.common.security.agent;

import java.util.*;
import java.util.regex.Pattern;

public final class AgentProtocol {
    public static final String F06_PROFILE="agent-analysis.f06.v1", F06_TYPE="agent-context-f06+jwt";
    public static final String PROFILE="agent-analysis.b06.v1";
    public static final String ISSUER="llmall-gateway-agent";
    public static final String AUDIENCE="llmall-agent-analysis-v1";
    public static final String CALLER="llmall-ai-agent";
    public static final String TYPE="agent-context+jwt";
    public static final String CONTEXT="x-agent-context", SERVICE="x-agent-service-token", PROFILE_HEADER="x-agent-protocol";
    public static final Set<String> SCOPES=Set.of("shop.analysis.read","traffic.read","orders.metrics.read","vouchers.metrics.read","notes.read");
    public static final List<String> LEGACY=List.of("authorization","x-refresh-token","user-info","x-internal-token","x-service-token");
    private AgentProtocol(){}
    public static String id(String value){
        if(value==null||!value.matches("[1-9][0-9]{0,18}"))throw AgentSecurityException.invalid();
        try {if(Long.parseLong(value)<=0)throw AgentSecurityException.invalid();}catch(NumberFormatException e){throw AgentSecurityException.invalid();}
        return value;
    }
    public static String scope(String method,String path,String shopId){
        pathId(shopId);
        if(!"GET".equals(method))throw new AgentSecurityException(403,"SCOPE_DENIED");
        String base="/internal/agent/shops/"+shopId;
        Map<String,String> paths=Map.of(base+"/analysis-access","shop.analysis.read",base+"/traffic","traffic.read",
                base+"/orders/metrics","orders.metrics.read",base+"/vouchers/metrics","vouchers.metrics.read",base+"/notes/summary","notes.read");
        String scope=paths.get(path);
        if(scope==null)throw new AgentSecurityException(403,"SCOPE_DENIED");
        return scope;
    }
    public static String pathId(String value){
        try{return id(value);}catch(AgentSecurityException invalid){throw new AgentSecurityException(400,"INVALID_ARGUMENT");}
    }
    public static Map<String,String> headers(Map<String,List<String>> raw){
        return headers(raw,PROFILE);
    }
    public static Map<String,String> headers(Map<String,List<String>> raw,String profile){
        Map<String,String> result=new HashMap<>();
        for(Map.Entry<String,List<String>> entry:raw.entrySet()){
            String key=entry.getKey().toLowerCase(Locale.ROOT);
            if(!(key.startsWith("x-agent-")||LEGACY.contains(key)||Set.of("x-tool-call-id","x-request-id","x-trace-id","role","userid","shopid").contains(key)))continue;
            List<String> values=entry.getValue();
            if(result.containsKey(key)||values==null||values.size()!=1||values.get(0)==null||values.get(0).length()>8192||values.get(0).matches("(?s).*[\\r\\n,].*"))
                throw new AgentSecurityException(400,"INVALID_ARGUMENT");
            result.put(key,values.get(0));
        }
        if(!profile.equals(result.get(PROFILE_HEADER)))throw new AgentSecurityException(400,"PROTOCOL_MISMATCH");
        for(String key:LEGACY)if(result.containsKey(key))throw AgentSecurityException.invalid();
        if(result.containsKey("role")||result.containsKey("userid")||result.containsKey("shopid"))throw AgentSecurityException.invalid();
        Set<String> allowed=Set.of(PROFILE_HEADER,CONTEXT,SERVICE,"x-tool-call-id","x-request-id","x-trace-id");
        if(!allowed.containsAll(result.keySet()))throw new AgentSecurityException(400,"INVALID_ARGUMENT");
        for(String key:List.of("x-tool-call-id","x-request-id","x-trace-id"))if(!result.containsKey(key))throw new AgentSecurityException(400,"INVALID_ARGUMENT");
        if(!Pattern.matches("[A-Za-z0-9._-]{1,100}",result.get("x-request-id"))||!Pattern.matches("[A-Za-z0-9._-]{1,64}",result.get("x-trace-id")))throw new AgentSecurityException(400,"INVALID_ARGUMENT");
        if(!result.get("x-tool-call-id").matches("[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"))throw new AgentSecurityException(400,"INVALID_ARGUMENT");
        return result;
    }
}
