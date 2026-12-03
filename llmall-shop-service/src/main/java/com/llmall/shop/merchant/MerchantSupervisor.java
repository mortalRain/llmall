package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.llmall.api.agent.MerchantToolRequest;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import com.zaxxer.hikari.HikariDataSource;
import org.springframework.core.env.Environment;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.sql.*;
import java.time.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicReference;

/** Dedicated Spring/JVM runner. Only the Supervisor credential is accepted. */
public final class MerchantSupervisor implements AutoCloseable {
    private static final String PREFIX="llmall.merchant-agent.";
    private final HikariDataSource source;
    private final MerchantDomainRead domains;
    private final HttpServer tools;
    private final ExecutorService io=Executors.newFixedThreadPool(2);
    private final ExecutorService calls=Executors.newFixedThreadPool(2);
    private final AtomicReference<Ticket> current=new AtomicReference<>();
    private final UUID scheduler=UUID.randomUUID();
    private final String checkpoint, checkpointSecret;
    private final java.util.function.Supplier<ProcessBuilder> workerLaunch;
    private final Clock clock=Clock.systemUTC();
    private final DockerMerchantWorker docker;
    private final boolean wp15Linux;
    private static final List<Long> WP15_SHOPS=List.of(707L,708L,709L,717L,718L,719L);
    private final java.util.function.Consumer<String> lifecycleProbe;
    private final java.net.http.HttpClient broker = java.net.http.HttpClient.newBuilder()
            .connectTimeout(Duration.ofSeconds(1)).followRedirects(java.net.http.HttpClient.Redirect.NEVER).build();

    private static final Set<String> FAILURE_CODES=Set.of("MODEL_TIMEOUT_UNKNOWN","MODEL_TRUNCATED","MODEL_FORMAT_INVALID",
            "MODEL_OUTCOME_UNKNOWN","MODEL_LIVE_UNAUTHORIZED","MODEL_INPUT_LIMIT","MODEL_OUTPUT_LIMIT","MODEL_CALL_LIMIT",
            "MODEL_COST_LIMIT","MODEL_CREDENTIAL_REQUIRED","MODEL_USAGE_UNKNOWN","MODEL_TOKEN_LIMIT","MODEL_MODE_INVALID",
            "SCOPE_UNSUPPORTED","INTENT_INVALID","EVIDENCE_INVALID","EVIDENCE_TOOL_UNKNOWN","FINDINGS_INVALID","CHECKPOINT_OUTCOME_UNKNOWN");

    public MerchantSupervisor(Environment env) throws IOException {
        this(env, MerchantSupervisor::fixedWorker);
    }

    // Package-private for isolated integration fixtures. The execution main never accepts an override.
    MerchantSupervisor(Environment env, java.util.function.Supplier<ProcessBuilder> workerLaunch) throws IOException {
        this(env, workerLaunch, DockerMerchantWorker.configured(env), point -> {});
    }

    MerchantSupervisor(Environment env, java.util.function.Supplier<ProcessBuilder> workerLaunch, DockerMerchantWorker docker,
                       java.util.function.Consumer<String> lifecycleProbe) throws IOException {
        this.workerLaunch=Objects.requireNonNull(workerLaunch);
        this.docker=docker;
        this.wp15Linux=MerchantDomainRead.wp15Linux(env);
        this.lifecycleProbe=lifecycleProbe;
        if(env.containsProperty(PREFIX+"python") || env.containsProperty(PREFIX+"worker-script"))
            throw new IllegalArgumentException("Obsolete direct Worker configuration");
        if(env.getProperty(PREFIX+"model-live-enabled",Boolean.class,false))
            throw new IllegalArgumentException("Worker live mode has no approved execution contract");
        for(String key:List.of("personal-password","scope-password","reader-password","recovery-password"))
            if(env.containsProperty(PREFIX+key))throw new IllegalArgumentException("Unexpected database credential in Supervisor");
        domains=new MerchantDomainRead(env);
        checkpoint=MerchantDomainRead.checkpointOrigin(env,env.getRequiredProperty(PREFIX+"checkpoint-origin"));
        checkpointSecret=MerchantToolRequest.checkSecret(env.getRequiredProperty(PREFIX+"checkpoint-sign"));
        tools=HttpServer.create(new InetSocketAddress("127.0.0.1",0),8);
        tools.setExecutor(calls);
        tools.createContext("/internal/merchant-agent/tools/",this::tool);
        try {source=MerchantJdbc.pool(env,"ops_supervisor_runtime","supervisor-password",false);}
        catch(RuntimeException failed){tools.stop(0);io.shutdownNow();calls.shutdownNow();throw failed;}
        tools.start();
    }

    private void tool(HttpExchange exchange) throws IOException {
        try {
            Ticket ticket=current.get();
            String header=exchange.getRequestHeaders().getFirst("X-Merchant-Permit");
            String raw=exchange.getRequestURI().getRawPath().substring("/internal/merchant-agent/tools/".length());
            if(ticket==null || header==null || !java.security.MessageDigest.isEqual(header.getBytes(StandardCharsets.UTF_8),
                    ticket.token.getBytes(StandardCharsets.UTF_8)) || !raw.matches("[1-9][0-9]{0,18}")
                    || !exchange.getRequestMethod().equals("GET") || exchange.getRequestURI().getRawQuery()!=null) {
                exchange.sendResponseHeaders(403,-1);return;
            }
            long shop=Long.parseLong(raw);
            if(!ticket.claim.shops.contains(shop)||clock.instant().isAfter(ticket.until)||!ticket.reads.add(shop)){
                exchange.sendResponseHeaders(403,-1);return;
            }
            ObjectNode result=domains.collect(new MerchantToolRequest(ticket.claim.user,shop,ticket.start,ticket.end,clock));
            byte[] bytes=MerchantLedger.bytes(result);
            ticket.observed.put(shop,result);
            exchange.getResponseHeaders().set("Content-Type","application/json");
            exchange.sendResponseHeaders(200,bytes.length);
            exchange.getResponseBody().write(bytes);
        } catch(IOException|RuntimeException unavailable) {
            if(exchange.getResponseCode()<0)exchange.sendResponseHeaders(503,-1);
        } catch(InterruptedException interrupted) {
            Thread.currentThread().interrupt();if(exchange.getResponseCode()<0)exchange.sendResponseHeaders(503,-1);
        } finally {exchange.close();}
    }

    public synchronized boolean dispatchOne() throws SQLException {
        JsonNode gate=control(source);
        if(!"NORMAL".equals(gate.path("mode").asText())||gate.path("restore_gap").asBoolean()
                ||!gate.path("activation_id").isTextual())return false;
        UUID epoch=uuid(gate,"dispatch_epoch"),activation=uuid(gate,"activation_id");
        Claim claim;
        try{claim=claim(epoch,activation);}
        catch(SQLException blocked){if("55000".equals(blocked.getSQLState()))return false;throw blocked;}
        if(claim==null)return false;
        if(docker!=null)return dispatchDocker(epoch,activation,claim);
        Process process=null;
        boolean consumed=false;
        try{
            Ticket ticket=new Ticket(claim,clock.instant().plusSeconds(13));
            ProcessBuilder builder=workerLaunch.get();
            builder.environment().clear();
            builder.environment().put("SystemRoot","C:\\Windows");
            builder.environment().put("WINDIR","C:\\Windows");
            builder.redirectError(ProcessBuilder.Redirect.DISCARD);
            process=builder.start();
            Process child=process;
            Future<byte[]> output=io.submit(()->{
                try(var stdout=child.getInputStream()){return stdout.readNBytes(300_001);}
            });
            Instant start=process.info().startInstant().orElseThrow(()->new IOException("process identity unavailable"));
            String identity=process.pid()+":"+start.toEpochMilli();
            consume(epoch,activation,claim,identity);
            consumed=true;
            current.set(ticket);
            try(var stdin=process.getOutputStream()){
                stdin.write(MerchantLedger.bytes(envelope(ticket)));
                stdin.write('\n');
            }
            if(!process.waitFor(12,TimeUnit.SECONDS)||process.exitValue()!=0||process.descendants().findAny().isPresent())
                throw new IOException("worker failed");
            byte[] raw=output.get(1,TimeUnit.SECONDS);
            if(raw.length>300000)throw new IOException("worker exceeded output bound");
            JsonNode response=MerchantLedger.JSON.readTree(raw);
            if(response.has("failure")){
                String code=response.path("failure").asText();
                logModelFailure(claim.task,code,response.path("usage"));
                throw new IOException("worker reported a bounded model failure");
            }
            byte[] report=validate(ticket,response.path("report"));
            String checkpointId=UUID.fromString(response.path("checkpoint_id").asText()).toString();
            byte[] evidence=MerchantLedger.hash(MerchantLedger.bytes(response.path("report").path("shops")));
            stage(epoch,activation,claim,identity,proof(claim.task,claim.generation,claim.worker,identity),checkpointId,report,evidence);
            return true;
        }catch(InterruptedException interrupted){
            stopChild(process);Thread.currentThread().interrupt();
            if(consumed)unknown(epoch,claim);
            return false;
        }catch(Exception failure){
            stopChild(process);
            org.slf4j.LoggerFactory.getLogger(MerchantSupervisor.class).warn("MERCHANT_EXECUTION_FAILED class={} sqlstate={}",
                    failure.getClass().getSimpleName(),failure instanceof SQLException?((SQLException)failure).getSQLState():"NONE");
            if(consumed)unknown(epoch,claim);
            return false;
        }finally{current.set(null);}
    }

    private boolean dispatchDocker(UUID epoch, UUID activation, Claim claim) throws SQLException {
        String id = null;
        Process attach = null;
        Future<DockerResult> exchange = null;
        try (Connection guard = source.getConnection()) {
            if (!DockerWorkerLedger.guard(guard, claim.generation)) throw new IOException("Docker execution guard busy");
            phase(claim,"C1");
            execute(source,"SELECT ops.register_docker_create(?,?,?,?,?,?,?::varchar,?::varchar,?::ops.sha256)",
                    epoch,activation,claim.task,claim.generation,claim.fence,docker.engineId(),docker.fixtureRun(),
                    docker.imageId(),docker.profileHash());
            phase(claim,"C2");
            id = docker.create(claim.generation);
            phase(claim,"C3");
            execute(source,"SELECT ops.record_docker_created(?,?::varchar)",claim.generation,id);
            phase(claim,"C4");
            String identity = "docker:" + id;
            boolean six=financeFixture(claim);
            Ticket ticket = new Ticket(claim, clock.instant().plusSeconds(six?25:13));
            long limit = System.nanoTime() + TimeUnit.SECONDS.toNanos(six?24:12);
            execute(source,"SELECT ops.consume_docker_start(?,?,?)",epoch,activation,claim.generation);
            phase(claim,"C5");
            remaining(limit);
            attach = docker.start(id, claim.generation);
            phase(claim,"ATTACH " + attach.pid() + " "
                    + attach.info().startInstant().map(Instant::toEpochMilli).orElse(-1L));
            phase(claim,"C6");
            remaining(limit);
            Process child = attach;
            exchange = io.submit(() -> exchangeDocker(child, ticket));
            DockerResult result = exchange.get(remaining(limit), TimeUnit.NANOSECONDS);
            if (!child.waitFor(remaining(limit), TimeUnit.NANOSECONDS) || child.exitValue() != 0
                    || !docker.exitedSuccessfully(id, claim.generation))
                throw new IOException("Docker Worker clean exit not proven");
            remaining(limit);
            phase(claim,"C9");
            stage(epoch, activation, claim, identity, proof(claim.task, claim.generation, claim.worker, identity),
                    result.checkpoint, result.report, result.evidence);
            phase(claim,"C10");
            return true;
        } catch (Exception failure) {
            boolean interrupted = failure instanceof InterruptedException;
            try {
                if (exchange != null) exchange.cancel(true);
                stopChild(attach);
                // The Recovery JVM owns reconciliation after the guard and lease expire.
            } catch (Exception unsolved) {
                org.slf4j.LoggerFactory.getLogger(MerchantSupervisor.class)
                        .warn("MERCHANT_DOCKER_QUIESCENCE_UNKNOWN generation={}", claim.generation);
            }
            org.slf4j.LoggerFactory.getLogger(MerchantSupervisor.class)
                    .warn("MERCHANT_DOCKER_EXECUTION_STOPPED generation={} class={}",
                            claim.generation, failure.getClass().getSimpleName());
            if (interrupted) Thread.currentThread().interrupt();
            return false;
        }
    }

    private void phase(Claim claim,String event) {
        if (!wp15Linux) {
            lifecycleProbe.accept(event);
            return;
        }
        lifecycleProbe.accept(MerchantLedger.JSON.createObjectNode().put("event",event)
            .put("taskId",claim.task.toString()).put("runId",claim.run.toString())
            .put("generationId",claim.generation.toString()).put("fenceToken",claim.fence)
            .put("datasetHash",claim.input.path("marketingFixtureHash").asText())
            .put("financialEvidenceBundleHash",claim.input.path("financialEvidenceBundleHash").asText()).toString());
    }

    private static long remaining(long limit) throws TimeoutException {
        long nanos = limit - System.nanoTime();
        if (nanos <= 0) throw new TimeoutException("Docker Worker deadline");
        return nanos;
    }

    private DockerResult exchangeDocker(Process child, Ticket ticket) throws Exception {
        var input = new java.io.BufferedInputStream(child.getInputStream());
        var output = child.getOutputStream();
        Map<String,Object> task = envelope(ticket);
        for (String key : List.of("tool_base", "tool_token", "checkpoint_base", "checkpoint_token"))
            task.remove(key);
        sendFrame(output, Map.of("kind", "task", "task", task));
        int[] used = {0};
        byte[] reportBytes = null;
        JsonNode report = null;
        String receipt = null;
        String fixtureHash=ticket.claim.input.path("marketingFixtureHash").asText("");
        boolean six=financeFixture(ticket.claim);
        while (true) {
            if (!clock.instant().isBefore(ticket.until)) throw new IOException("Docker Worker ticket expired");
            JsonNode frame = readFrame(input, used);
            if (frame == null) throw new IOException("Docker Worker sent no result");
            if (used[0] > 0 && ticket.reads.isEmpty()) phase(ticket.claim,"C7");
            switch (frame.path("kind").asText()) {
                case "tool":
                    String name = frame.path("shop").asText("");
                    if (frame.size() != 2 || !frame.path("shop").isTextual() || !name.matches("[1-9][0-9]{0,18}"))
                        throw new IOException("Invalid tool frame");
                    long shop = Long.parseLong(name);
                    if (receipt != null || !ticket.claim.shops.contains(shop) || !ticket.reads.add(shop))
                        throw new IOException("Worker tool request outside granted scope");
                    ObjectNode observed = domains.collect(new MerchantToolRequest(ticket.claim.user, shop, ticket.start, ticket.end, clock));
                    ticket.observed.put(shop, observed);
                    sendFrame(output, Map.of("status", 200, "body", new String(MerchantLedger.bytes(observed), StandardCharsets.UTF_8)));
                    break;
                case "checkpoint":
                    phase(ticket.claim,"C8");
                    if (receipt != null || frame.size() != 2 || !frame.path("body").isTextual())
                        throw new IOException("Invalid checkpoint frame");
                    reportBytes = frame.path("body").textValue().getBytes(StandardCharsets.UTF_8);
                    if (reportBytes.length > 262144) throw new IOException("Checkpoint body too large");
                    report = MerchantLedger.JSON.readTree(reportBytes);
                    validate(ticket, report);
                    if(report.has("marketingEvidence") || report.has("financialEvidence"))
                        throw new IOException("Worker supplied a trusted evidence field");
                    var request = java.net.http.HttpRequest.newBuilder(java.net.URI.create(checkpoint + "/checkpoint/" + ticket.claim.run))
                            .timeout(Duration.ofSeconds(six?15:fixtureHash.isEmpty()?2:7)).header("Content-Type", "application/json")
                            .header("X-Checkpoint-Permit", signCheckpoint(ticket.claim.run, ticket.until,fixtureHash));
                    if(!fixtureHash.isEmpty()){
                        if(!fixtureHash.matches("[a-f0-9]{64}"))throw new IOException("Invalid fixture binding");
                        request.header("X-Merchant-Fixture-Hash",fixtureHash);
                    }
                    var reply = broker.send(request.POST(java.net.http.HttpRequest.BodyPublishers.ofByteArray(reportBytes)).build(),
                            java.net.http.HttpResponse.BodyHandlers.ofInputStream());
                    try (var body = reply.body()) {
                        if (reply.statusCode() != 200) throw new IOException("Checkpoint broker refused report");
                        int maxReceipt=fixtureHash.isEmpty()?2048:263168;
                        byte[] received=body.readNBytes(maxReceipt+1);
                        if(received.length>maxReceipt)throw new IOException("Checkpoint receipt too large");
                        JsonNode checkpointReceipt=MerchantLedger.JSON.readTree(received);
                        receipt=uuid(checkpointReceipt,"checkpoint_id").toString();
                        if(!fixtureHash.isEmpty()){
                            reportBytes=checkpointReceipt.path("report").asText("").getBytes(StandardCharsets.UTF_8);
                            if(reportBytes.length>262144)throw new IOException("Expanded report too large");
                            JsonNode expanded=MerchantLedger.JSON.readTree(reportBytes);
                            if(!expanded.isObject())throw new IOException("Invalid bound report");
                            ObjectNode base=((ObjectNode)expanded).deepCopy();
                            JsonNode evidence=base.remove(six?"financialEvidence":"marketingEvidence");
                            if(!base.equals(report) || evidence==null)
                                throw new IOException("Checkpoint report binding");
                            if (six) {
                                if (!"wp15-financial-bundle.v1".equals(evidence.path("contractVersion").asText())
                                    || !ticket.claim.input.path("financialEvidenceBundleHash")
                                           .equals(evidence.path("financialEvidenceBundleHash")))
                                    throw new IOException("Checkpoint financial bundle binding");
                            } else if (!fixtureHash.equals(evidence.path("manifest").path("source").path("datasetHash").asText())) {
                                throw new IOException("Checkpoint marketing report binding");
                            }
                        }
                        sendFrame(output, Map.of("status",200,
                                "body",new String(MerchantLedger.bytes(Map.of("checkpoint_id",receipt)),StandardCharsets.UTF_8)));
                    }
                    break;
                case "result":
                    if (frame.has("failure")) {
                        logModelFailure(ticket.claim.task, frame.path("failure").asText(), frame.path("usage"));
                        throw new IOException("Docker Worker reported a model failure");
                    }
                    if (receipt == null || frame.size() != 3 || !receipt.equals(frame.path("checkpoint_id").asText())
                            || !report.equals(frame.path("report")))
                        throw new IOException("Docker Worker result disagrees with accepted checkpoint");
                    output.close();
                    if (readFrame(input, used) != null) throw new IOException("Trailing Docker Worker frame");
                    return new DockerResult(receipt, reportBytes, MerchantLedger.hash(MerchantLedger.bytes(report.path("shops"))));
                default:
                    throw new IOException("Unknown Docker Worker frame");
            }
        }
    }

    private static JsonNode readFrame(java.io.InputStream stream, int[] used) throws IOException {
        var bytes = new java.io.ByteArrayOutputStream();
        for (int value; (value = stream.read()) != -1;) {
            if (++used[0] > 300000) throw new IOException("Docker Worker exceeded output bound");
            if (value == '\n') {
                var reader = MerchantLedger.JSON.reader().with(com.fasterxml.jackson.core.JsonParser.Feature.STRICT_DUPLICATE_DETECTION)
                        .with(com.fasterxml.jackson.databind.DeserializationFeature.FAIL_ON_TRAILING_TOKENS);
                JsonNode frame = reader.readTree(bytes.toByteArray());
                if (frame == null || !frame.isObject()) throw new IOException("Expected a Docker Worker object frame");
                return frame;
            }
            bytes.write(value);
        }
        if (bytes.size() != 0) throw new IOException("Truncated Docker Worker frame");
        return null;
    }

    private static void sendFrame(java.io.OutputStream stream, Map<String,Object> data) throws IOException {
        byte[] raw = MerchantLedger.bytes(data);
        if (raw.length >= 300000) throw new IOException("Docker Worker input frame exceeded limit");
        stream.write(raw);
        stream.write('\n');
        stream.flush();
    }

    private static final class DockerResult {
        final String checkpoint;
        final byte[] report, evidence;
        DockerResult(String checkpoint, byte[] report, byte[] evidence) {
            this.checkpoint = checkpoint;
            this.report = report;
            this.evidence = evidence;
        }
    }

    private static void stopChild(Process process){
        if(process==null)return;
        process.descendants().forEach(ProcessHandle::destroyForcibly);
        if(process.isAlive())process.destroyForcibly();
    }

    private static void logModelFailure(UUID task,String code,JsonNode usage){
        String model=usage.path("model").asText();
        if(!Set.of("mock-merchant-v1","deepseek-flash").contains(model))model="NOT_STARTED";
        String cost=usage.path("estimated_usd").asText();
        if(!cost.matches("0\\.[0-9]{6}"))cost="UNKNOWN_COST";
        org.slf4j.LoggerFactory.getLogger(MerchantSupervisor.class).warn(
                "MERCHANT_MODEL_NOT_PUBLISHED task={} code={} model={} calls={} in={} out={} ms={} failures={} estimated_usd={}",
                task,FAILURE_CODES.contains(code)?code:"WORKER_RESULT_INVALID",model,
                safeCounter(usage,"requests",2),safeCounter(usage,"input_tokens",24000),safeCounter(usage,"output_tokens",2400),
                safeCounter(usage,"elapsed_ms",12000),safeCounter(usage,"failures",2),cost);
    }

    private static int safeCounter(JsonNode usage,String key,int limit){
        JsonNode value=usage.path(key);
        return value.isIntegralNumber()&&value.canConvertToInt()&&value.intValue()>=0&&value.intValue()<=limit?value.intValue():0;
    }

    static ProcessBuilder fixedWorker() {
        Path root=Path.of("C:\\Program Files\\llmall-worker");
        return new ProcessBuilder("C:\\Program Files\\PowerShell\\7\\pwsh.exe","-NoProfile","-NonInteractive",
                "-File",root.resolve("Launch-Worker.ps1").toString()).directory(root.toFile());
    }

    private Map<String,Object> envelope(Ticket ticket){
        Claim c=ticket.claim;
        Map<String,Object> args=new LinkedHashMap<>();
        args.put("task_id",c.task.toString());args.put("run_id",c.run.toString());
        args.put("generation_id",c.generation.toString());args.put("fence",c.fence);
        args.put("shops",c.shops.stream().map(Objects::toString).toArray(String[]::new));
        args.put("start",ticket.start.toString());args.put("end",ticket.end.toString());
        if(c.input.has("question"))args.put("question",c.input.path("question").textValue());
        args.put("tool_base","http://127.0.0.1:"+tools.getAddress().getPort());args.put("tool_token",ticket.token);
        args.put("checkpoint_base",checkpoint);args.put("checkpoint_token",signCheckpoint(c.run,ticket.until,""));
        return args;
    }

    private String signCheckpoint(UUID run,Instant through,String fixtureHash){
        try{
            long time=through.getEpochSecond();
            Mac mac=Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(checkpointSecret.getBytes(StandardCharsets.UTF_8),"HmacSHA256"));
            String binding=run+":"+time;
            if(!fixtureHash.isEmpty())binding+=":merchant-marketing-evidence.v1:"+fixtureHash;
            return time+"."+MerchantLedger.hex(mac.doFinal(binding.getBytes(StandardCharsets.US_ASCII)));
        }catch(java.security.GeneralSecurityException error){throw new IllegalStateException(error);}
    }

    private boolean financeFixture(Claim claim) {
        return wp15Linux && claim.shops.equals(WP15_SHOPS) && !claim.input.has("question")
            && "wp15-financial-bundle.v1".equals(claim.input.path("financialEvidenceContract").asText())
            && claim.input.path("financialEvidenceBundleHash").asText().matches("[a-f0-9]{64}")
            && claim.input.path("marketingFixtureHash").asText().matches("[a-f0-9]{64}");
    }

    private byte[] validate(Ticket ticket,JsonNode report)throws IOException{
        Claim c=ticket.claim;
        int shopCount=c.shops.size();
        if(!report.isObject()||!c.task.equals(uuid(report,"task_id"))||!c.run.equals(uuid(report,"run_id"))
                ||!c.generation.equals(uuid(report,"generation_id"))||report.path("fence").asLong()!=c.fence
                ||!ticket.start.toString().equals(report.path("start").asText())||!ticket.end.toString().equals(report.path("end").asText())
                ||!report.path("shops").isArray()||shopCount<1||(shopCount>3&&!financeFixture(c))
                ||report.path("shops").size()!=shopCount || ticket.observed.size()!=shopCount
                ||!report.path("findings").isArray())throw new IOException("worker result binding");
        boolean questionBound=c.input.has("question");
        if(questionBound && (!c.input.path("question").equals(report.path("question"))
                ||!report.path("intent").isObject()||!report.path("plan").isObject()||!report.path("model_usage").isObject()
                ||!report.path("intent").path("store_count").isIntegralNumber()
                ||!report.path("plan").path("tool_calls").isIntegralNumber()
                ||!report.path("intent").path("store_count").asText().equals(Integer.toString(shopCount))
                ||!report.path("plan").path("tool_calls").asText().equals(Integer.toString(shopCount))
                ||!report.path("coverage_warnings").isArray()||report.path("coverage_warnings").size()>48))
            throw new IOException("worker question binding");
        if(!questionBound && report.has("question"))throw new IOException("legacy worker report shape");
        Map<String,Set<String>> evidenceByShop=new HashMap<>();
        Map<String,JsonNode> evidenceRows=new HashMap<>();
        for(int i=0;i<shopCount;i++){
            long id=c.shops.get(i);
            JsonNode observed=ticket.observed.get(id);
            if(observed==null)throw new IOException("missing Java evidence");
            JsonNode expected=MerchantLedger.JSON.readTree(MerchantLedger.bytes(observed));
            if(!expected.equals(report.path("shops").get(i)))throw new IOException("worker changed Java evidence");
            Set<String> evidence=new HashSet<>();
            expected.path("items").forEach(item->{
                String key=item.path("id").asText();
                evidence.add(key);
                evidenceRows.put(key,item);
            });
            evidenceByShop.put(Long.toString(id),evidence);
        }
        for(JsonNode finding:report.path("findings")){
            Set<String> ids=evidenceByShop.get(finding.path("shop_id").asText());
            if(ids==null||!finding.path("evidence_ids").isArray()||finding.path("evidence_ids").isEmpty())
                throw new IOException("worker finding binding");
            String peer=finding.path("comparison_shop_id").asText("");
            Set<String> peerIds=evidenceByShop.get(peer);
            if(!peer.isEmpty() && (!questionBound||peer.equals(finding.path("shop_id").asText())||peerIds==null
                    ||finding.path("evidence_ids").size()!=2||!ids.contains(finding.path("evidence_ids").get(0).asText())
                    ||!peerIds.contains(finding.path("evidence_ids").get(1).asText())))
                throw new IOException("worker peer evidence");
            if(peer.isEmpty())for(JsonNode id:finding.path("evidence_ids"))
                if(!ids.contains(id.asText()))throw new IOException("worker finding evidence");
        }
        Set<String> warned=new HashSet<>();
        for(JsonNode warning:report.path("coverage_warnings")){
            String id=warning.path("evidence_id").asText();
            JsonNode source=evidenceRows.get(id);
            String status=warning.path("status").asText();
            if(!questionBound||!warning.isObject()||warning.size()!=4||source==null||!warned.add(id)
                    ||!Set.of("PARTIAL","UNAVAILABLE").contains(status)
                    ||!source.path("shop_id").equals(warning.path("shop_id"))
                    ||!source.path("metric").equals(warning.path("metric"))
                    ||!source.path("status").equals(warning.path("status")))
                throw new IOException("worker coverage evidence");
        }
        byte[] bytes=MerchantLedger.bytes(report);
        if(bytes.length>262144)throw new IOException("report exceeds maximum");
        return bytes;
    }

    private Claim claim(UUID epoch,UUID activation)throws SQLException {
        try(Connection c=source.getConnection()) {
            c.setAutoCommit(false);
            try(PreparedStatement q=c.prepareStatement(
                    "SELECT * FROM ops.claim_next_personal_task(?,?,?,?,?,?,?,?::ops.sha256)")){
                q.setObject(1,epoch);q.setObject(2,activation);
                for(int i=3;i<=5;i++)q.setObject(i,UUID.randomUUID());
                q.setObject(6,scheduler);
                UUID worker=UUID.randomUUID();
                q.setObject(7,worker);
                q.setBytes(8,MerchantLedger.hash((docker == null ? "merchant-report-pg" : "merchant-docker-v50").getBytes(StandardCharsets.US_ASCII)));
                Claim result=null;
                try(ResultSet r=q.executeQuery()){
                    if(r.next()){
                        Array values=r.getArray("shop_ids");
                        try{
                            List<Long> shops=new ArrayList<>();
                            for(Object shop:(Object[])values.getArray())shops.add(Long.valueOf(shop.toString()));
                            result=new Claim(r,worker,shops);
                        }finally{values.free();}
                    }
                }
                if(result!=null&&docker==null&&result.input.has("marketingFixtureHash")){
                    c.rollback();
                    org.slf4j.LoggerFactory.getLogger(MerchantSupervisor.class)
                            .warn("MERCHANT_FIXTURE_REQUIRES_DOCKER");
                    return null;
                }
                c.commit();
                return result;
            } catch(SQLException|RuntimeException e) {
                c.rollback();
                throw e;
            }
        }
    }

    private void consume(UUID e,UUID a,Claim c,String identity)throws SQLException{
        execute(source,"SELECT ops.consume_permit(?,?,?,?,?,?,?,?, 'EXECUTE'::ops.permit_type,?,"
                +"'agent-worker',?::varchar,?::ops.sha256,?,NULL,NULL)",e,a,c.task,c.run,c.attempt,c.generation,c.fence,
                c.permit,c.worker,identity,c.inputHash,c.run.toString());
    }
    private void stage(UUID e,UUID a,Claim c,String identity,byte[] proof,String checkpointId,byte[] report,byte[] evidence)throws SQLException{
        execute(source,"SELECT ops.stage_personal_report(?,?,?,?,?,?,?::varchar,?::ops.sha256,?::varchar,?,?::ops.sha256)",
                e,a,c.task,c.generation,c.fence,c.worker,identity,proof,checkpointId,report,evidence);
    }
    private void unknown(UUID epoch,Claim c)throws SQLException {
        try{execute(source,"SELECT ops.mark_unknown(?,?,?,?,?,?)",epoch,epoch,c.task,3L,c.generation,c.fence);}
        catch(SQLException conflict){
            if(!"55000".equals(conflict.getSQLState()))throw conflict;
            // A concurrent cancellation increments the CAS version. No other retry can start the worker.
            execute(source,"SELECT ops.mark_unknown(?,?,?,?,?,?)",epoch,epoch,c.task,4L,c.generation,c.fence);
        }
    }
    static void execute(HikariDataSource ds,String fixed,Object... params)throws SQLException{
        try(Connection c=ds.getConnection();PreparedStatement q=c.prepareStatement(fixed)){
            for(int i=0;i<params.length;i++){
                if(params[i] instanceof byte[])q.setBytes(i+1,(byte[])params[i]);else q.setObject(i+1,params[i]);
            }
            q.execute();
        }
    }
    static byte[] proof(UUID task,UUID generation,UUID worker,String identity){
        return MerchantLedger.hash(("merchant-exited-v1:"+task+":"+generation+":"+worker+":"+identity+":0").getBytes(StandardCharsets.US_ASCII));
    }
    static JsonNode control(HikariDataSource ds)throws SQLException{
        try(Connection c=ds.getConnection();Statement s=c.createStatement();ResultSet r=s.executeQuery("SELECT ops.read_control_snapshot()")){
            if(!r.next())throw new SQLException("missing merchant gate");
            return MerchantLedger.json(r.getString(1));
        }
    }
    static UUID uuid(JsonNode node,String name){return UUID.fromString(node.path(name).asText());}

    @Override public void close(){tools.stop(0);calls.shutdownNow();io.shutdownNow();source.close();}

    private static final class Claim {
        final UUID task,run,attempt,generation,permit,worker;
        final long fence,user;
        final List<Long> shops;
        final byte[] inputHash;
        final JsonNode input;
        Claim(ResultSet r,UUID worker,List<Long> shops)throws SQLException{
            task=r.getObject("task_id",UUID.class);run=r.getObject("run_id",UUID.class);attempt=r.getObject("attempt_id",UUID.class);
            generation=r.getObject("generation_id",UUID.class);permit=r.getObject("permit_id",UUID.class);this.worker=worker;
            fence=r.getLong("fence");user=r.getLong("user_id");this.shops=List.copyOf(shops);
            inputHash=r.getBytes("input_hash");input=MerchantLedger.json(r.getString("input_binding"));
        }
    }
    private static final class Ticket {
        final Claim claim;
        final Instant until;
        final String token=UUID.randomUUID().toString()+"."+UUID.randomUUID();
        final LocalDate start,end;
        final Set<Long> reads=ConcurrentHashMap.newKeySet();
        final Map<Long,ObjectNode> observed=new ConcurrentHashMap<>();
        Ticket(Claim claim,Instant until){
            this.claim=claim;this.until=until;
            start=LocalDate.parse(claim.input.path("start").asText());end=LocalDate.parse(claim.input.path("end").asText());
        }
    }
}
