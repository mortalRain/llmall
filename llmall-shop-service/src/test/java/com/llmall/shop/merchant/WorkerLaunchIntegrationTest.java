package com.llmall.shop.merchant;

import com.llmall.api.agent.MerchantToolRequest;
import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.time.Clock;
import java.time.LocalDate;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.mock.env.MockEnvironment;
import static org.junit.jupiter.api.Assertions.*;

/** Isolated runtime only. The production main never accepts the test bootstrap location. */
@EnabledIfEnvironmentVariable(named="AG45_INTEGRATION", matches="1")
class WorkerLaunchIntegrationTest {
    private static final String PREFIX="llmall.merchant-agent.";
    private static String e(String name) { return Objects.requireNonNull(System.getenv("AG45_"+name),name); }

    @Test
    void exactWorkerPipeProtocolAndRecoveryPublish() throws Exception {
        MockEnvironment settings=new MockEnvironment();
        settings.setProperty(PREFIX+"postgres-url",e("JDBC"));
        settings.setProperty(PREFIX+"supervisor-password",e("SUP"));
        settings.setProperty(PREFIX+"checkpoint-origin",e("BROKER"));
        settings.setProperty(PREFIX+"checkpoint-sign",e("SIGN"));
        var endpoints=HttpServer.create(new InetSocketAddress("127.0.0.1",0),8);
        Map<String,String> keys=new HashMap<>();
        Set<Long> shops=ConcurrentHashMap.newKeySet();
        for (String domain : List.of("shop","trade","promotion","content")) {
            String secret=UUID.randomUUID().toString()+UUID.randomUUID();
            keys.put(domain,secret);
            settings.setProperty(PREFIX+domain+"-secret",secret);
            settings.setProperty(PREFIX+domain+"-origin","http://127.0.0.1:"+endpoints.getAddress().getPort());
        }
        endpoints.createContext("/internal/merchant-agent/",exchange -> {
            try {
                String domain=exchange.getRequestURI().getPath().substring("/internal/merchant-agent/".length());
                Map<String,String> query=new HashMap<>();
                for(String part:exchange.getRequestURI().getRawQuery().split("&")){
                    String[] kv=part.split("=",2); query.put(kv[0],kv[1]);
                }
                long shop=Long.parseLong(query.get("shop"));
                var clock=Clock.systemUTC();
                var request=new MerchantToolRequest(Long.parseLong(query.get("user")),shop,
                        LocalDate.parse(query.get("start")),LocalDate.parse(query.get("end")),clock);
                if(!Set.of(101L,202L,303L).contains(shop) || request.user!=18 ||
                        !request.verified(domain,keys.get(domain),exchange.getRequestHeaders().getFirst("X-Merchant-Delegation"),clock)){
                    exchange.sendResponseHeaders(403,-1);return;
                }
                if(domain.equals("shop"))shops.add(shop);
                List<String> metrics=Map.of(
                        "shop",List.of("pv_7d","uv_daily_sum","uv_period"),
                        "trade",List.of("orders_created","trade_paid_orders","trade_confirmed_cents","verified_vouchers","exact_paid_orders"),
                        "promotion",List.of("coupon_claimed","coupon_used","active_coupon_types"),
                        "content",List.of("review_count","review_samples")).get(domain);
                var rows=MerchantLedger.JSON.createArrayNode();
                for(String metric:metrics){
                    boolean available=Set.of("pv_7d","trade_paid_orders","coupon_claimed","coupon_used").contains(metric);
                    var row=rows.addObject().put("source","llmall-"+domain+"-service").put("metric",metric)
                            .put("status",available?"AVAILABLE":"UNAVAILABLE")
                            .put("unit",metric.equals("review_samples")?"TEXT":metric.equals("trade_confirmed_cents")?"CNY_FEN":"COUNT")
                            .put("note","synthetic");
                    if(available)row.put("value",metric.equals("coupon_claimed")?500:metric.equals("pv_7d")?2000:10);
                    else row.putNull("value");
                }
                var reply=domain.equals("shop")?MerchantLedger.JSON.createObjectNode().put("shopName","Synthetic "+shop).set("metrics",rows):rows;
                byte[] bytes=MerchantLedger.bytes(reply);
                exchange.sendResponseHeaders(200,bytes.length);
                exchange.getResponseBody().write(bytes);
            } catch(RuntimeException invalid) {if(exchange.getResponseCode()<0)exchange.sendResponseHeaders(403,-1);}
            finally {exchange.close();}
        });
        endpoints.start();
        try (MerchantSupervisor supervisor=new MerchantSupervisor(settings, () ->
                new ProcessBuilder(e("PWSH"),"-NoProfile","-NonInteractive","-File",e("WORKER_FIXTURE")))) {
            assertTrue(supervisor.dispatchOne(),"actual Supervisor did not stage a candidate report");
            assertEquals(Set.of(101L,202L,303L),shops);
            System.out.println("AG45_SUPERVISOR_STAGED_THREE_STORES");
        } finally {endpoints.stop(0);}
        String javaExe=Path.of(System.getProperty("java.home"),"bin","java.exe").toString();
        String cp=System.getProperty("surefire.test.class.path",System.getProperty("java.class.path"));
        ProcessBuilder recovery=new ProcessBuilder(javaExe,"-cp",cp,MerchantExecutionMain.class.getName(),"recovery");
        recovery.environment().clear();
        recovery.environment().putAll(Map.of("SYSTEMROOT","C:\\Windows","WINDIR","C:\\Windows",
            "LLMALL_MERCHANT_AGENT_EXECUTION_ENABLED","true","LLMALL_MERCHANT_AGENT_POSTGRES_URL",e("JDBC"),
            "LLMALL_MERCHANT_AGENT_RECOVERY_PASSWORD",e("REC"),"LLMALL_MERCHANT_AGENT_CHECKPOINT_ORIGIN",e("BROKER"),
            "LLMALL_MERCHANT_AGENT_CHECKPOINT_VERIFY",e("VERIFY")));
        recovery.redirectError(ProcessBuilder.Redirect.DISCARD);
        recovery.redirectOutput(ProcessBuilder.Redirect.DISCARD);
        Process child=recovery.start();
        try {
            boolean done=false;
            try(var conn=java.sql.DriverManager.getConnection(e("JDBC"),"ag30_admin",e("AUDIT"));
                var q=conn.prepareStatement("SELECT state::text FROM ops.ops_task WHERE task_id=?")){
                q.setObject(1,UUID.fromString(e("TASK")));
                for (int i=0;i<36 && child.isAlive();i++){
                    try(var result=q.executeQuery()){
                        if(result.next()&&"SUCCEEDED".equals(result.getString(1))){done=true;break;}
                    }
                    Thread.sleep(250);
                }
            }
            assertTrue(done,"separate recovery JVM did not publish the exact checkpoint");
            System.out.println("AG45_INDEPENDENT_RECOVERY_PUBLISHED");
        } finally {
            child.destroyForcibly();
            assertTrue(child.waitFor(4,TimeUnit.SECONDS));
        }
    }
}
