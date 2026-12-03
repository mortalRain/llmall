package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import java.net.http.HttpClient;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.time.Duration;
import java.util.Map;
import java.util.UUID;
import org.springframework.core.env.MapPropertySource;
import org.springframework.core.env.StandardEnvironment;

/** Isolated coordinator process entry point. All job identities come from PostgreSQL. */
public final class ContributionLifecyclePublicationBridge {
    public static void main(String[] args) throws Exception {
        boolean linux=linuxProfile();
        if (!linux && !"wp14-isolated".equals(System.getenv("WP14_RUNTIME_PROFILE")))
            throw new IllegalStateException("CONTRIBUTION_LIFECYCLE_PROFILE_DENIED");
        boolean ownerQuery=linux && args.length==1 && "--owner".equals(args[0]);
        if (args.length!=0 && !ownerQuery)
            throw new IllegalArgumentException("Use the coordinator input stream");
        var input=MerchantLedger.json(new String(System.in.readAllBytes(),StandardCharsets.UTF_8));
        if (ownerQuery) {
            try {
                requireOwner(input,input.path("shopId").asLong());
                System.out.println("OWNER");
            } catch (IllegalStateException error) {
                if (!"OWNER_REVOKED".equals(error.getMessage())) throw error;
                System.out.println("DENIED");
            }
            return;
        }
        var env=new StandardEnvironment();
        // Reuse the protected WP13 publisher profile in the isolated child only.
        env.setActiveProfiles("wp13-isolated");
        env.getPropertySources().addFirst(new MapPropertySource("wp14-isolated",
                Map.of("llmall.merchant-agent.contribution-synthetic-enabled","true")));
        UUID job=UUID.fromString(input.path("jobId").asText());
        UUID lease=UUID.fromString(input.path("leaseOwner").asText());
        try (var connection=DriverManager.getConnection(local(input,"database","jdbc:postgresql://127.0.0.1:"),
                "wp13_writer",input.path("writerPassword").asText())) {
            connection.setAutoCommit(false);
            try (var command=connection.prepareStatement(
                    "SELECT task_id,run_id,shop_id,checkpoint_id,generation_id,report_hash,fence_token,report_version,"
                    +"dataset_hash,idempotency_key FROM contribution.contribution_publication_job "
                    +"WHERE job_id=? AND lease_owner=? AND state='READY' AND lease_until>clock_timestamp() FOR UPDATE")) {
                command.setObject(1,job);
                command.setObject(2,lease);
                try (var row=command.executeQuery()) {
                    if (!row.next()) throw new IllegalStateException("CONTRIBUTION_LEASE_LOST");
                    UUID task=row.getObject("task_id",UUID.class);
                    long shop=row.getLong("shop_id");
                    long fence=row.getLong("fence_token");
                    String report=row.getString("report_hash");
                    String checkpoint=row.getString("checkpoint_id");
                    String dataset=row.getString("dataset_hash");
                    UUID key=row.getObject("idempotency_key",UUID.class);
                    var receipt=MerchantLedger.JSON.createObjectNode().put("runId",row.getString("run_id"))
                            .put("generationId",row.getString("generation_id")).put("checkpointId",checkpoint)
                            .put("reportHash",report).put("fence",fence);
                    var ledger=input.path("ledger");
                    long review=input.path("reviewVersion").asLong();
                    if (!task.toString().equals(ledger.at("/binding/taskId").asText()) ||
                        !receipt.path("runId").equals(ledger.at("/binding/runId")) ||
                        !receipt.path("generationId").equals(ledger.at("/binding/generationId")) ||
                        !report.equals(ledger.at("/binding/reportHash").asText()) ||
                        !checkpoint.equals(ledger.at("/binding/checkpointId").asText()) ||
                        !dataset.equals(ledger.at("/binding/datasetHash").asText()) ||
                        ledger.at("/binding/fence").asLong()!=fence || ledger.at("/binding/reportVersion").asLong()!=fence ||
                        ledger.at("/binding/actualReviewVersion").asLong(-1)!=review)
                        throw new IllegalStateException("CONTRIBUTION_LEDGER_JOB_MISMATCH");
                    var http=HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(1)).build();
                    var service=new MerchantContributionPublicationService(env,(taskId,shopId)->{
                        requireOwner(input,shop);
                        MerchantContributionReadService.verifyCheckpoint(http,local(input,"broker","http://127.0.0.1:"),
                                input.path("checkpointVerify").asText(),taskId,receipt);
                        return new MerchantContributionPublicationService.Release(taskId,shopId,receipt,
                                fence,review,input.path("reviewHash").asText(),report,checkpoint,ledger.path("ledgerHash").asText());
                    });
                    var published=service.publish(connection,task,shop,ledger,key);
                    requireOwner(input,shop);
                    confirm(connection,job,lease,published);
                    barrier("BEFORE_COMMIT",input);
                    connection.commit();
                    barrier("AFTER_COMMIT",input);
                    System.out.println(published);
                }
            } catch (Throwable failure) {
                connection.rollback();
                throw failure;
            }
        }
    }

    private static void confirm(Connection connection,UUID job,UUID lease,JsonNode receipt) throws SQLException {
        boolean rejected=receipt.has("rejected");
        try (var command=connection.prepareStatement(
            "UPDATE contribution.contribution_publication_job SET state=?,publication_id=?,error_code=?,"
            +"lease_owner=NULL,lease_until=NULL,updated_at=clock_timestamp() WHERE job_id=? AND lease_owner=? AND state='READY'")) {
            command.setString(1,rejected?"FAILED_FINAL":"PUBLISHED");
            command.setObject(2,rejected?null:UUID.fromString(receipt.path("publicationId").asText()));
            command.setString(3,rejected?receipt.path("rejected").asText():null);
            command.setObject(4,job);
            command.setObject(5,lease);
            if (command.executeUpdate()!=1) throw new SQLException("CONTRIBUTION_LEASE_LOST");
        }
    }

    private static void requireOwner(JsonNode input,long shop) {
        try (var connection=DriverManager.getConnection(local(input,"mysql","jdbc:mysql://127.0.0.1:"),
                "fixture_read",input.path("mysqlPassword").asText());
             var statement=connection.prepareStatement("SELECT role FROM shop_staff WHERE user_id=? AND shop_id=?")) {
            statement.setQueryTimeout(3);
            statement.setLong(1,input.path("actor").asLong());
            statement.setLong(2,shop);
            try (var row=statement.executeQuery()) {
                if (!row.next() || !"OWNER".equals(row.getString(1)))
                    throw new IllegalStateException("OWNER_REVOKED");
            }
        } catch (SQLException error) {
            throw new IllegalStateException("OWNER_LOOKUP_UNAVAILABLE",error);
        }
    }

    private static String local(JsonNode input,String field,String prefix) {
        String value=input.path(field).asText();
        if (!linuxProfile()) {
            if (!value.startsWith(prefix)) throw new IllegalArgumentException("Expected isolated loopback endpoint");
            return value;
        }
        String allowed;
        switch(field) {
            case "database": allowed="jdbc:postgresql://postgres-ledger:5432/contribution_lab(\\?.+)?"; break;
            case "mysql": allowed="jdbc:mysql://mysql-fixture:3306/llmall-shop(\\?.+)?"; break;
            case "broker": allowed="http://broker:8100"; break;
            default: throw new IllegalArgumentException("Unknown isolated endpoint");
        }
        if (!value.matches(allowed) || value.contains("@") || value.contains(","))
            throw new IllegalArgumentException("Expected isolated Compose endpoint");
        return value;
    }

    private static boolean linuxProfile() {
        return "wp15-isolated".equals(System.getenv("WP15_RUNTIME_PROFILE"));
    }

    private static void barrier(String phase,JsonNode input) throws InterruptedException {
        if (!phase.equals(input.path("fault").asText())) return;
        System.out.println("{\"faultBarrier\":\""+phase+"\"}");
        System.out.flush();
        Thread.sleep(45_000);
    }
}
