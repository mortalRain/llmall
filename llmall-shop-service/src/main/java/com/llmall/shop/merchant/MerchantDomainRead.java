package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.llmall.api.agent.MerchantToolRequest;
import org.springframework.core.env.Environment;
import java.io.IOException;
import java.io.InputStream;
import java.net.URI;
import java.net.http.*;
import java.time.Clock;
import java.time.Duration;
import java.util.*;

final class MerchantDomainRead {
    private final Map<String,String> endpoints=new HashMap<>(),secrets=new HashMap<>();
    private final Clock clock=Clock.systemUTC();
    private final HttpClient http=HttpClient.newBuilder().connectTimeout(Duration.ofMillis(700))
            .followRedirects(HttpClient.Redirect.NEVER).build();

    MerchantDomainRead(Environment env){
        for(String domain:List.of("shop","trade","promotion","content")){
            String name="llmall.merchant-agent."+domain;
            endpoints.put(domain,privateOrigin(env,env.getRequiredProperty(name+"-origin")));
            secrets.put(domain,MerchantToolRequest.checkSecret(env.getRequiredProperty(name+"-secret")));
        }
        if(new HashSet<>(secrets.values()).size()!=secrets.size())throw new IllegalArgumentException("Domain credentials overlap");
    }

    ObjectNode collect(MerchantToolRequest request) throws IOException,InterruptedException {
        JsonNode shop=fetch("shop",request);
        if(!shop.path("shopName").isTextual()||!shop.path("metrics").isArray())
            throw new IOException("invalid shop or authorization response");
        ObjectNode result=MerchantLedger.JSON.createObjectNode().put("shop_id",Long.toString(request.shop))
                .put("shop_name",shop.path("shopName").asText()).put("start",request.start.toString())
                .put("end",request.end.toString());
        ArrayNode items=result.putArray("items");
        append(items,shop.path("metrics"),request);
        for(String domain:List.of("trade","promotion","content")){
            try{append(items,fetch(domain,request),request);}
            catch(IOException failure){
                // Preserve each unavailable metric. Absence is not a zero-valued observation.
                List<String> names=domain.equals("trade")?List.of("orders_created","trade_paid_orders","trade_confirmed_cents",
                               "verified_vouchers","exact_paid_orders"):domain.equals("promotion")?
                        List.of("coupon_claimed","coupon_used","active_coupon_types"):List.of("review_count","review_samples");
                for(String metric:names) append(items,List.of(unavailable("llmall-"+domain+"-service",metric,"接口暂不可用")),request);
            }
        }
        append(items,List.of(unavailable("llmall-search-service","unavailable_search","缺少门店级搜索数据")),request);
        return result;
    }

    private static ObjectNode unavailable(String source,String name,String note){
        ObjectNode m=MerchantLedger.JSON.createObjectNode().put("source",source).put("metric",name)
                .put("status","UNAVAILABLE").put("unit",name.endsWith("_cents")?"CNY_FEN":name.equals("review_samples")?"TEXT":"COUNT").put("note",note);
        m.putNull("value");
        return m;
    }

    private JsonNode fetch(String domain,MerchantToolRequest request)throws IOException,InterruptedException{
        HttpRequest req=HttpRequest.newBuilder(URI.create(endpoints.get(domain)+"/internal/merchant-agent/"+domain
                +"?user="+request.user+"&shop="+request.shop+"&start="+request.start+"&end="+request.end))
                .timeout(Duration.ofMillis(1300)).header("X-Merchant-Delegation",request.sign(domain,secrets.get(domain),clock)).GET().build();
        HttpResponse<InputStream> response=http.send(req,HttpResponse.BodyHandlers.ofInputStream());
        try(InputStream body=response.body()){
            if(response.statusCode()!=200)throw new IOException("merchant domain unavailable");
            byte[] data=body.readNBytes(32769);
            if(data.length>32768)throw new IOException("merchant domain too large");
            return MerchantLedger.JSON.readTree(data);
        }
    }

    private static void append(ArrayNode target,Iterable<JsonNode> source,MerchantToolRequest request)throws IOException{
        List<ObjectNode> ready=new ArrayList<>();
        for(JsonNode m:source){
            if(ready.size()+target.size()>=80 || !m.path("source").isTextual() || !m.path("metric").isTextual()
                    || !m.path("status").isTextual() || !m.path("unit").isTextual() || !m.path("note").isTextual()
                    || !m.has("value")) throw new IOException("invalid metric envelope");
            ObjectNode one=MerchantLedger.JSON.createObjectNode().put("source",m.get("source").asText())
                    .put("metric",m.get("metric").asText()).put("shop_id",Long.toString(request.shop))
                    .put("status",m.get("status").asText()).put("unit",m.get("unit").asText()).put("note",m.get("note").asText());
            if(m.get("value").isNull())one.putNull("value");else {
                try{one.put("value",Long.parseLong(m.get("value").asText()));}
                catch(NumberFormatException invalid){throw new IOException("invalid merchant metric");}
            }
            one.put("id",MerchantLedger.hex(MerchantLedger.hash(MerchantLedger.bytes(List.of(request.start.toString(),
                    request.end.toString(),one.deepCopy())))));
            ready.add(one);
        }
        ready.forEach(target::add);
    }

    static boolean wp15Linux(Environment env) {
        return env.acceptsProfiles(org.springframework.core.env.Profiles.of("wp15-isolated"))
            && env.getProperty("llmall.merchant-agent.wp15-linux-isolated",Boolean.class,false);
    }

    static String privateOrigin(Environment env,String value) {
        if (wp15Linux(env) && Set.of("http://shop:8080","http://trade:8080","http://promotion:8080",
                                    "http://content:8080","http://broker:8100").contains(value)) return value;
        return privateOrigin(value);
    }

    static String checkpointOrigin(Environment env,String value) {
        if (wp15Linux(env) && "http://broker:8100".equals(value)) return value;
        String origin=privateOrigin(value);
        if (!origin.startsWith("http://127.0.0.1:"))
            throw new IllegalArgumentException("Checkpoint broker must be local");
        return origin;
    }

    static String privateOrigin(String value) {
        if(!value.matches("http://127\\.0\\.0\\.1:[1-9][0-9]{0,4}|https://[A-Za-z0-9.-]+(?::[1-9][0-9]{0,4})?"))
            throw new IllegalArgumentException("Merchant origin must be private loopback or HTTPS");
        return value;
    }
}
