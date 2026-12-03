package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.llmall.api.agent.MerchantToolRequest;
import com.zaxxer.hikari.HikariDataSource;
import org.springframework.core.env.Environment;
import java.io.IOException;
import java.net.URI;
import java.net.http.*;
import java.sql.*;
import java.time.Duration;
import java.util.*;
import static com.llmall.shop.merchant.MerchantSupervisor.uuid;

/** Separate publisher credential. Never launches or retries a worker. */
public final class MerchantRecovery implements AutoCloseable {
    private static final String PREFIX="llmall.merchant-agent.";
    private final HikariDataSource source;
    private final DockerMerchantWorker docker;
    private final java.util.function.Consumer<String> lifecycleProbe;
    private final String checkpoint,verifySecret;
    private final boolean wp15Linux;
    private final HttpClient http=HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(1))
            .followRedirects(HttpClient.Redirect.NEVER).build();

    public MerchantRecovery(Environment env) {
        this(env,DockerMerchantWorker.configured(env),point -> {});
    }

    MerchantRecovery(Environment env,DockerMerchantWorker docker, java.util.function.Consumer<String> lifecycleProbe) {
        this.docker=docker;
        this.wp15Linux=MerchantDomainRead.wp15Linux(env);
        this.lifecycleProbe=lifecycleProbe;
        for(String key:List.of("personal-password","scope-password","reader-password","supervisor-password","checkpoint-sign"))
            if(env.containsProperty(PREFIX+key))throw new IllegalArgumentException("Unexpected credential in merchant recovery");
        checkpoint=MerchantDomainRead.checkpointOrigin(env,env.getRequiredProperty(PREFIX+"checkpoint-origin"));
        verifySecret=MerchantToolRequest.checkSecret(env.getRequiredProperty(PREFIX+"checkpoint-verify"));
        source=MerchantJdbc.pool(env,"ops_recovery_runtime","recovery-password",false);
    }

    public synchronized boolean publishOne()throws SQLException,IOException,InterruptedException {
        if (docker != null) {
            org.slf4j.LoggerFactory.getLogger(MerchantRecovery.class).debug("NEXT50_RECOVERY_POLL");
            reconcileDocker();
        }
        JsonNode gate=MerchantSupervisor.control(source);
        if(!"NORMAL".equals(gate.path("mode").asText())||gate.path("restore_gap").asBoolean()
                ||!gate.path("activation_id").isTextual())return false;
        Stage stage;
        try(Connection c=source.getConnection();Statement q=c.createStatement();
            ResultSet r=q.executeQuery("SELECT * FROM ops.read_staged_personal_report()")) {
            stage = r.next() ? new Stage(r) : null;
        }
        if (stage == null) return false;
        try (Connection guard = source.getConnection()) {
            if (stage.identity.startsWith("docker:") && !DockerWorkerLedger.guard(guard, stage.generation)) return false;
            return verifyAndPublish(gate,stage);
        }
    }

    private boolean verifyAndPublish(JsonNode gate, Stage stage) throws SQLException, IOException, InterruptedException {
        if(!executionGone(stage))return false;
        byte[] processProof=MerchantSupervisor.proof(stage.task,stage.generation,stage.worker,stage.identity);
        if(!java.security.MessageDigest.isEqual(stage.proof,processProof))return false;
        HttpRequest get=HttpRequest.newBuilder(URI.create(checkpoint+"/checkpoint/"+stage.run+"/"+stage.checkpointId))
                .timeout(Duration.ofSeconds(2)).header("X-Checkpoint-Verify",verifySecret).GET().build();
        HttpResponse<String> checked=http.send(get,HttpResponse.BodyHandlers.ofString());
        if(checked.statusCode()!=200||checked.body().length()>2048)return false;
        JsonNode state=MerchantLedger.json(checked.body());
        if(!stage.task.equals(uuid(state,"task_id"))||!stage.run.equals(uuid(state,"run_id"))
                ||!stage.generation.equals(uuid(state,"generation_id"))||stage.fence!=state.path("fence").asLong()
                ||!MerchantLedger.hex(stage.reportHash).equals(state.path("report_hash").asText()))return false;
        try {
            MerchantSupervisor.execute(source,"SELECT ops.publish_personal_report(?,?,?,?,?,?::ops.sha256,?::varchar,?::ops.sha256)",
                    uuid(gate,"dispatch_epoch"),uuid(gate,"activation_id"),stage.task,stage.generation,stage.fence,
                    stage.reportHash,stage.checkpointId.toString(),processProof);
        } catch (SQLException conflict) {
            if ("55000".equals(conflict.getSQLState())) return false;
            throw conflict;
        }
        if (wp15Linux) {
            lifecycleProbe.accept(MerchantLedger.JSON.createObjectNode().put("event","REPORT_PUBLISHED")
                .put("taskId",stage.task.toString()).put("runId",stage.run.toString())
                .put("generationId",stage.generation.toString()).put("checkpointId",stage.checkpointId.toString())
                .put("fenceToken",stage.fence).put("reportHash",MerchantLedger.hex(stage.reportHash)).toString());
        } else {
            lifecycleProbe.accept("C11");
        }
        return true;
    }

    private void reconcileDocker() throws SQLException, InterruptedException {
        try (Connection c = source.getConnection()) {
            c.setAutoCommit(false);
            UUID generation;
            String state;
            String id;
            boolean configurationMatches;
            try (PreparedStatement select = c.prepareStatement("SELECT * FROM ops.lock_docker_recovery(?::varchar,?)")) {
                select.setString(1, docker.fixtureRun());
                select.setObject(2, docker.engineId());
                try (ResultSet row = select.executeQuery()) {
                    if (!row.next()) return;
                    generation = row.getObject("generation_id", UUID.class);
                    state = row.getString("state");
                    id = row.getString("container_id");
                    configurationMatches = docker.imageId().equals(row.getString("image_id"))
                            && docker.name(generation).equals(row.getString("container_name"))
                            && java.security.MessageDigest.isEqual(docker.profileHash(), row.getBytes("profile_hash"));
                }
            }
            if (!DockerWorkerLedger.guard(c,generation)) return;
            String result = "IDENTITY_CONFLICT";
            if (configurationMatches) {
                try {
                    result = docker.recover(generation,id,"CLEANUP_PENDING".equals(state), point -> {
                        if (wp15Linux) lifecycleProbe.accept(MerchantLedger.JSON.createObjectNode()
                            .put("event",point).put("generationId",generation.toString()).put("state",state).toString());
                        else lifecycleProbe.accept(point);
                    });
                    if (result.matches("[a-f0-9]{64}")) { id = result; result = "ADOPTED"; }
                } catch (DockerMerchantWorker.IdentityConflict mismatch) {
                    result = "IDENTITY_CONFLICT";
                } catch (InterruptedException interrupted) {
                    throw interrupted;
                } catch (Exception unavailable) {
                    result = "ENGINE_UNAVAILABLE";
                }
            }
            if ("REMOVED_UNSTARTED".equals(result) && !"CREATED".equals(state)) result="REMOVED";
            try (PreparedStatement update = c.prepareStatement("SELECT ops.record_docker_recovery_observation(?,?,?::varchar,?)")) {
                update.setObject(1,generation);
                update.setString(2,state);
                update.setString(3,id);
                update.setString(4,result);
                update.execute();
            }
            c.commit();
        }
    }

    private boolean executionGone(Stage stage) throws InterruptedException {
        if (stage.identity.startsWith("docker:")) {
            if (docker == null) return false;
            try { return docker.exitedSuccessfully(stage.identity.substring(7), stage.generation); }
            catch (InterruptedException interrupted) { throw interrupted; }
            catch (Exception unknown) { return false; }
        }
        return docker == null && processGone(stage.identity);
    }

    private boolean processGone(String identity) {
        if(!identity.matches("[1-9][0-9]{0,17}:[0-9]{1,16}"))return false;
        String[] parts=identity.split(":");
        long pid=Long.parseLong(parts[0]), observedStart=Long.parseLong(parts[1]);
        Optional<ProcessHandle> handle=ProcessHandle.of(pid);
        if(handle.isEmpty()||!handle.get().isAlive())return true;
        return handle.get().info().startInstant().map(time->time.toEpochMilli()!=observedStart).orElse(false);
    }
    @Override public void close(){source.close();}

    private static final class Stage {
        final UUID task,run,generation,worker,checkpointId;
        final long fence;
        final String identity;
        final byte[] reportHash,proof;
        Stage(ResultSet row)throws SQLException{
            task=row.getObject("task_id",UUID.class);run=row.getObject("run_id",UUID.class);
            generation=row.getObject("generation_id",UUID.class);worker=row.getObject("worker_id",UUID.class);
            checkpointId=UUID.fromString(row.getString("checkpoint_id"));fence=row.getLong("fence");
            identity=row.getString("process_identity");reportHash=row.getBytes("report_hash");proof=row.getBytes("process_proof");
        }
    }
}
