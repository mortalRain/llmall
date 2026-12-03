package com.llmall.api.agent;

import com.llmall.common.security.agent.AgentProtocol;
import com.llmall.common.security.agent.AgentSecurityException;
import java.math.BigDecimal;
import java.time.*;
import java.time.temporal.ChronoUnit;
import java.util.*;

/** Narrow agent-read.v1 builders shared by the unregistered M1 read components. */
public final class M1ReadContract {
    public static final long MAX = 9007199254740991L;
    public static final ZoneId ZONE = ZoneId.of("Asia/Shanghai");
    private M1ReadContract() {}
    public static final class Window {
        public final String shopId;
        public final LocalDate from, to;
        public Window(String shopId, Map<String,List<String>> query, Clock clock, boolean orders) {
            this.shopId=AgentProtocol.pathId(shopId);
            Set<String> allowed=new HashSet<>(Arrays.asList("from","to","timezone","includeToday"));
            if(orders)allowed.add("orderType");
            if(!allowed.containsAll(query.keySet()))throw invalid();
            for(List<String> v:query.values())if(v==null||v.size()!=1||v.get(0)==null)throw invalid();
            try {
                String start=single(query,"from",null),end=single(query,"to",null);
                from=LocalDate.parse(start);to=LocalDate.parse(end);
                if(!from.toString().equals(start)||!to.toString().equals(end))throw invalid();
            }catch(RuntimeException bad){throw invalid();}
            if(!"Asia/Shanghai".equals(single(query,"timezone","Asia/Shanghai")))throw invalid();
            String today=single(query,"includeToday","false");
            if(!Set.of("true","false").contains(today))throw invalid();
            if(orders&&!"ALL".equals(single(query,"orderType","ALL")))throw invalid();
            LocalDate now=LocalDate.now(clock.withZone(ZONE));
            long days=ChronoUnit.DAYS.between(from,to);
            if(days<1||days>31||from.isBefore(now.minusDays(90)))throw new AgentSecurityException(400,"RANGE_TOO_LARGE");
            if(to.isAfter(now.plusDays("true".equals(today)?1:0)))throw invalid();
        }
        public List<LocalDate> dates(){List<LocalDate> values=new ArrayList<>();for(LocalDate d=from;d.isBefore(to);d=d.plusDays(1))values.add(d);return values;}
    }
    private static String single(Map<String,List<String>> q,String k,String fallback){return q.containsKey(k)?q.get(k).get(0):fallback;}
    public static AgentSecurityException invalid(){return new AgentSecurityException(400,"INVALID_ARGUMENT");}
    public static AgentSecurityException badData(){return new AgentSecurityException(422,"SOURCE_DATA_INVALID");}
    public static long number(Object value){
        if(value==null)throw badData();
        try {long n=new BigDecimal(value.toString()).longValueExact();if(n<0)throw badData();if(n>MAX)throw new AgentSecurityException(422,"METRIC_OVERFLOW");return n;}
        catch(ArithmeticException|NumberFormatException bad){throw badData();}
    }
    public static long add(long a,long b){try{return number(Math.addExact(a,b));}catch(ArithmeticException bad){throw new AgentSecurityException(422,"METRIC_OVERFLOW");}}
    public static Map<String,Object> metric(Long value,String unit,String precision,String coverage,String status,String reason,String source){
        Map<String,Object> m=new LinkedHashMap<>();m.put("value",value);m.put("unit",unit);m.put("status",status);m.put("precision",precision);m.put("coverage",coverage);m.put("reason",reason);m.put("sourceId",source);return m;
    }
    public static Map<String,Object> available(long value,String unit,String precision,String source){return metric(number(value),unit,precision,"UNKNOWN","AVAILABLE",null,source);}
    public static Map<String,Object> unavailable(String status,String unit,String reason,String source){return metric(null,unit,"UNKNOWN","UNSUPPORTED".equals(status)?"NOT_APPLICABLE":"UNKNOWN",status,reason,source);}
    public static Map<String,Object> response(Window w,Clock clock,String source,List<String> missing,List<String> limitations,Map<String,Object> data){
        Map<String,Object> meta=new LinkedHashMap<>();meta.put("schemaVersion","agent-read.v1");meta.put("metricVersion","metrics.v1");meta.put("queryId",UUID.randomUUID().toString());meta.put("shopId",w.shopId);meta.put("source",source);meta.put("from",w.from.toString());meta.put("to",w.to.toString());meta.put("timezone","Asia/Shanghai");meta.put("observedAt",OffsetDateTime.now(clock).format(java.time.format.DateTimeFormatter.ISO_OFFSET_DATE_TIME));meta.put("completeThrough",null);meta.put("coverageStart",null);meta.put("missingDates",missing);meta.put("limitations",limitations);
        Map<String,Object> body=new LinkedHashMap<>();body.put("meta",meta);body.put("data",data);return body;
    }
}
