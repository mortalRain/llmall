package com.llmall.shop.merchant;

import com.llmall.api.agent.MerchantToolRequest;
import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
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
@EnabledIfEnvironmentVariable(named="AG48_INTEGRATION", matches="1")
class DockerWorkerIntegrationTest {
    public static void main(String[] args) throws Exception {
        if (!"1".equals(System.getenv("AG48_INTEGRATION")) || args.length != 1)
            throw new IllegalArgumentException("Explicit synthetic fixture required");
        DockerWorkerIntegrationTest fixture = new DockerWorkerIntegrationTest();
        if ("execute".equals(args[0])) fixture.exactDockerProtocolAndRecoveryPublish();
        else if ("recover".equals(args[0]) && "1".equals(System.getenv("AG49_RECOVER"))) fixture.recoverUntilSettled();
        else throw new IllegalArgumentException("Unknown fixture entry");
    }

    private static final String PREFIX="llmall.merchant-agent.";
    private static String e(String name) { return Objects.requireNonNull(System.getenv("AG48_"+name),name); }

    @Test
    void exactDockerProtocolAndRecoveryPublish() throws Exception {
        MockEnvironment settings=new MockEnvironment();
        settings.setProperty(PREFIX+"postgres-url",e("JDBC"));
        settings.setProperty(PREFIX+"supervisor-password",e("SUP"));
        settings.setProperty(PREFIX+"checkpoint-origin",e("BROKER"));
        settings.setProperty(PREFIX+"checkpoint-sign",e("SIGN"));
        settings.setProperty(PREFIX+"worker-docker-next48","true");
        settings.setProperty(PREFIX+"worker-image-id",e("IMAGE"));
        settings.setProperty(PREFIX+"worker-fixture-run",e("RUN"));
        String goldenPath=System.getenv("AG51_FIXTURE");
        var golden=goldenPath==null?null:MerchantLedger.JSON.readTree(Path.of(goldenPath).toFile());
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
                    if(available)row.put("value",metric.equals("coupon_claimed") ? (shop == 101 ? 500 : 20) : metric.equals("pv_7d") ? 200 : 10);
                    else row.putNull("value");
                }
                if(golden!=null) rows=(com.fasterxml.jackson.databind.node.ArrayNode)golden.path("toolMetrics").path(Long.toString(shop)).path(domain);
                var reply=domain.equals("shop")?MerchantLedger.JSON.createObjectNode().put("shopName","Synthetic "+shop).set("metrics",rows):rows;
                byte[] bytes=MerchantLedger.bytes(reply);
                exchange.sendResponseHeaders(200,bytes.length);
                exchange.getResponseBody().write(bytes);
            } catch(RuntimeException invalid) {if(exchange.getResponseCode()<0)exchange.sendResponseHeaders(403,-1);}
            finally {exchange.close();}
        });
        String batch = System.getenv("AG48_TASKS");
        endpoints.start();
        Process child = System.getenv("AG49_POINT") == null ? startRecovery() : null;
        try (GoldenMerchantFixture merchant = golden==null?null:new GoldenMerchantFixture(settings,golden);
             MerchantSupervisor supervisor = new MerchantSupervisor(settings, MerchantSupervisor::fixedWorker, DockerMerchantWorker.configured(settings), DockerWorkerIntegrationTest::haltAt);
             var audit = java.sql.DriverManager.getConnection(e("JDBC"), "ag30_admin", e("AUDIT"));
             var query = audit.prepareStatement("SELECT t.state::text, coalesce(d.state,''), coalesce(d.last_result,'') "
                     + "FROM ops.ops_task t LEFT JOIN ops.ops_docker_worker d USING(task_id) WHERE t.task_id=?")) {
            List<String> tasks=merchant!=null?List.of(merchant.submit().toString()):
                    batch==null?List.of(e("TASK")):List.of(batch.split(","));
            int count = 0;
            for (String task : tasks) {
                int sample = ++count;
                System.out.println("AG48_SAMPLE_START " + sample);
                shops.clear();
                long begin = System.nanoTime();
                assertTrue(supervisor.dispatchOne(), "actual Supervisor did not stage a candidate report");
                long staged = System.nanoTime();
                assertEquals(Set.of(101L, 202L, 303L), shops);
                System.out.println("AG48_SUPERVISOR_STAGED_THREE_STORES");
                boolean done = false;
                query.setObject(1, UUID.fromString(task));
                for (int i = 0; i < 36 && child != null && child.isAlive(); i++) {
                    try (var result = query.executeQuery()) {
                        if (result.next() && "SUCCEEDED".equals(result.getString(1))) {
                            done = true;
                            break;
                        }
                    }
                    Thread.sleep(100);
                }
                long published = System.nanoTime();
                assertTrue(done, "separate Recovery JVM did not publish the exact checkpoint");
                assertWorkerReclaimed();
                if(merchant!=null)merchant.verifyAccessAndExport(UUID.fromString(task));
                long reclaimed = System.nanoTime();
                System.out.println("AG48_INDEPENDENT_RECOVERY_PUBLISHED");
                System.out.printf(Locale.ROOT, "AG48_SAMPLE %d %.3f %.3f %.3f%n", sample,
                        (staged - begin) / 1e6, (published - begin) / 1e6, (reclaimed - published) / 1e6);
            }
        } finally {
            endpoints.stop(0);
            if (child != null) {
                child.destroyForcibly();
                assertTrue(child.waitFor(4, TimeUnit.SECONDS));
            }
        }
    }

    private static Process startRecovery() throws java.io.IOException {
        String javaExe=Path.of(System.getProperty("java.home"),"bin","java.exe").toString();
        String cp=System.getProperty("surefire.test.class.path",System.getProperty("java.class.path"));
        ProcessBuilder recovery=new ProcessBuilder(javaExe,"-cp",cp,MerchantExecutionMain.class.getName(),"recovery");
        recovery.environment().clear();
        recovery.environment().putAll(Map.of("SYSTEMROOT","C:\\Windows","WINDIR","C:\\Windows",
            "LLMALL_MERCHANT_AGENT_EXECUTION_ENABLED","true","LLMALL_MERCHANT_AGENT_POSTGRES_URL",e("JDBC"),
            "LLMALL_MERCHANT_AGENT_RECOVERY_PASSWORD",e("REC"),"LLMALL_MERCHANT_AGENT_CHECKPOINT_ORIGIN",e("BROKER"),
            "LLMALL_MERCHANT_AGENT_CHECKPOINT_VERIFY",e("VERIFY")));
        recovery.environment().put("LLMALL_MERCHANT_AGENT_WORKER_DOCKER_NEXT48","true");
        recovery.environment().put("LLMALL_MERCHANT_AGENT_WORKER_IMAGE_ID",e("IMAGE"));
        recovery.environment().put("LLMALL_MERCHANT_AGENT_WORKER_FIXTURE_RUN",e("RUN"));
        recovery.redirectError(ProcessBuilder.Redirect.DISCARD);
        String metrics = System.getenv("AG50_RECOVERY_LOG");
        recovery.redirectOutput(metrics == null ? ProcessBuilder.Redirect.DISCARD :
                ProcessBuilder.Redirect.to(Path.of(metrics).toFile()));
        return recovery.start();
    }

    private static void assertWorkerReclaimed() throws Exception {
        long limit = System.nanoTime() + TimeUnit.SECONDS.toNanos(6);
        while (System.nanoTime() < limit) {
            Process list = new ProcessBuilder("D:/Docker/resources/bin/docker.exe", "--host",
                    "npipe:////./pipe/dockerDesktopLinuxEngine", "ps", "-aq",
                    "--filter", "label=run-id=" + e("RUN"), "--filter", "label=generation")
                    .redirectError(ProcessBuilder.Redirect.DISCARD).start();
            byte[] output = list.getInputStream().readNBytes(4096);
            assertTrue(list.waitFor(3, TimeUnit.SECONDS));
            assertEquals(0, list.exitValue());
            if (output.length == 0) return;
            Thread.sleep(100);
        }
        fail("published Docker Worker not reclaimed before Recovery test shutdown");
    }

    private static void haltAt(String point) {
        if (point.startsWith("ATTACH ")) {
            System.out.println("AG49_" + point);
            System.out.flush();
        }
        if (point.equals(System.getenv("AG49_POINT"))) {
            System.out.println("AG49_HALT " + point + " " + ProcessHandle.current().pid());
            System.out.flush();
            Runtime.getRuntime().halt(49);
        }
    }

    @Test
    @EnabledIfEnvironmentVariable(named="AG49_RECOVER", matches="1")
    void recoverUntilSettled() throws Exception {
        MockEnvironment settings = new MockEnvironment();
        settings.setProperty(PREFIX + "postgres-url", e("JDBC"));
        settings.setProperty(PREFIX + "recovery-password", e("REC"));
        settings.setProperty(PREFIX + "checkpoint-origin", e("BROKER"));
        settings.setProperty(PREFIX + "checkpoint-verify", e("VERIFY"));
        settings.setProperty(PREFIX + "worker-docker-next48", "true");
        settings.setProperty(PREFIX + "worker-image-id", e("IMAGE"));
        settings.setProperty(PREFIX + "worker-fixture-run", e("RUN"));
        UUID task = UUID.fromString(e("TASK"));
        var injected = new java.util.concurrent.atomic.AtomicBoolean();
        String command = System.getenv("AG49_INJECT");
        DockerMerchantWorker adapter = new DockerMerchantWorker(e("IMAGE"), e("RUN"), (timeout, argv) -> {
            if ("rm".equals(argv[0])) System.out.println("AG49_REMOVE " + argv[1]);
            boolean matches = argv[0].equals(command) ||
                    ("inspect".equals(command) && argv.length > 1 && "container".equals(argv[0]) && command.equals(argv[1]));
            if (matches && injected.compareAndSet(false,true)) {
                System.out.println("DOCKER_ENGINE_CONTROL_PLANE_UNAVAILABLE_INJECTION " + command);
                throw new java.io.IOException("Injected control plane unavailable");
            }
            return DockerMerchantWorker.nativeCommand(timeout,argv);
        });
        System.out.println("AG49_RECOVERY_PID " + ProcessHandle.current().pid());
        try (MerchantRecovery recovery = new MerchantRecovery(settings, adapter, DockerWorkerIntegrationTest::haltAt);
             var audit = java.sql.DriverManager.getConnection(e("JDBC"), "ag30_admin", e("AUDIT"));
             var query = audit.prepareStatement("SELECT t.state::text, coalesce(d.state,''), coalesce(d.last_result,'') "
                     + "FROM ops.ops_task t LEFT JOIN ops.ops_docker_worker d USING(task_id) WHERE t.task_id=?")) {
            query.setObject(1, task);
            String expected = java.util.Objects.requireNonNull(System.getenv("AG49_EXPECT"));
            long limit = System.nanoTime() + TimeUnit.SECONDS.toNanos(42);
            boolean settled = false;
            boolean unavailableWasDurable = false;
            while (System.nanoTime() < limit) {
                boolean published = recovery.publishOne();
                if (!expected.equals("SUCCEEDED")) assertFalse(published,"Uncertain task was published");
                try (var row = query.executeQuery()) {
                    assertTrue(row.next());
                    if ("ENGINE_UNAVAILABLE".equals(row.getString(3))) unavailableWasDurable = true;
                    if (expected.equals(row.getString(1)) && ("CLEANED".equals(row.getString(2))
                            || ("1".equals(System.getenv("AG49_EXPECT_CONFLICT")) && "QUARANTINED".equals(row.getString(2)))
                            || (System.getenv("AG50_REQUIRE_CLEANED") == null && "ABSENCE_UNPROVEN".equals(row.getString(3)))
                            || ("RUNNING".equals(expected) && row.getString(2).isEmpty()))) {
                        settled = true;
                        break;
                    }
                }
                Thread.sleep(350);
            }
            assertTrue(settled, "lifecycle did not settle");
            if (command != null) assertTrue(injected.get() && unavailableWasDurable, "outage state was not durable");
            assertFalse(recovery.publishOne(), "duplicate recovery may not publish");
            System.out.println("AG49_RECOVERY_PASS");
        }
    }

}
