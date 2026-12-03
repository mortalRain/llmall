package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.llmall.common.exception.CommonException;
import com.llmall.api.agent.MerchantToolRequest;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Profile;
import org.springframework.core.env.Environment;
import org.springframework.stereotype.Service;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.sql.Connection;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.UUID;

@Service
@Profile("(wp13-isolated | wp15-isolated) & !prod & !production")
@ConditionalOnProperty(name={"llmall.merchant-agent.api-enabled","llmall.merchant-agent.marketing-enabled",
        "llmall.merchant-agent.contribution-synthetic-enabled"},havingValue="true")
final class MerchantContributionReadService {
    static final String MODEL="merchant-contribution-read-model.v1";
    static final String LEDGER="merchant-contribution-ledger.v1";
    private static final String SCOPE="SYNTHETIC_ONLY";
    private static final List<String> METRICS=List.of("paidOrderCount","totalGrossMerchandise","totalCustomerPaid",
            "totalMerchantDiscount","totalPlatformSubsidy","totalRefund","totalPlatformSubsidyReversal","totalNetSales",
            "totalCOGS","totalInventoryRecovery","totalPlatformCommission","totalPaymentFee","totalFulfillmentCost",
            "totalOtherVariableCost","totalContribution","contributionMarginRate","refundRate","contributionPerPaidOrder","sampleStatus");
    private static final List<String> CONSISTENCY=List.of("reportHash","checkpointId","reviewVersion","ledgerHash");
    private final MerchantReviewApi reviews;
    private final MerchantContributionPublicationRepository publications=new MerchantContributionPublicationRepository();
    private final MerchantContributionCurrentPointerRepository pointers=new MerchantContributionCurrentPointerRepository();
    private final String dbUrl,dbUser,dbPassword;
    private final boolean lifecycle;
    private final String checkpointOrigin, checkpointVerify;
    private final HttpClient http=HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(1))
            .followRedirects(HttpClient.Redirect.NEVER).build();

    MerchantContributionReadService(MerchantReviewApi reviews,Environment env) {
        this.reviews=reviews;
        boolean linux=List.of(env.getActiveProfiles()).equals(List.of("wp15-isolated"))
                && env.getProperty("llmall.merchant-agent.wp15-linux-isolated",Boolean.class,false);
        if (!linux) MerchantContributionPublicationService.requireProfile(env);
        String prefix="llmall.merchant-agent.";
        lifecycle=env.getProperty(prefix+"contribution-lifecycle-enabled",Boolean.class,false);
        dbUrl=env.getRequiredProperty(prefix+"contribution-db");
        if (!(linux ? "jdbc:postgresql://postgres-ledger:5432/contribution_lab".equals(dbUrl)
                : dbUrl.startsWith("jdbc:postgresql://127.0.0.1:")))
            throw new IllegalArgumentException("Contribution database must be the local fixture");
        dbUser=env.getRequiredProperty(prefix+"contribution-reader");
        dbPassword=env.getRequiredProperty(prefix+"contribution-reader-password");
        checkpointOrigin=MerchantDomainRead.checkpointOrigin(env,env.getRequiredProperty(prefix+"checkpoint-origin"));
        checkpointVerify=MerchantToolRequest.checkSecret(env.getRequiredProperty(prefix+"checkpoint-verify"));
    }

    private Connection connect() throws SQLException {
        var properties=new java.util.Properties();
        properties.setProperty("user",dbUser);
        properties.setProperty("password",dbPassword);
        properties.setProperty("connectTimeout","2");
        properties.setProperty("socketTimeout","4");
        return DriverManager.getConnection(dbUrl,properties);
    }

    JsonNode read(UUID task,long shop,boolean historical,Map<String,String> consistency) {
        var authority=reviews.contributionAuthority(task,shop);
        try (var connection=connect()) {
            connection.setReadOnly(true);
            var publication=publications.find(connection,task,shop);
            if (publication==null) {
                if (lifecycle && !historical && authority.at("/source/datasetHash").isTextual())
                    return lifecycleStatus(connection,task,shop,authority);
                throw error("CONTRIBUTION_NOT_AVAILABLE",404);
            }
            if (historical==pointers.isCurrent(connection,shop,publication.id))
                throw error(historical?"CONTRIBUTION_NOT_HISTORICAL":"STALE_REPORT",409);
            var source=authority.path("source");
            var metadata=publication.metadata;
            if (!source.path("reportHash").equals(metadata.path("reportHash")) ||
                    !source.path("checkpointId").equals(metadata.path("checkpointId")))
                throw error("STALE_REPORT",409);
            if (!historical && !digest(authority.path("current")).equals(metadata.path("reviewHash").asText()))
                throw error("STALE_REVIEW",409);
            String shopId=Long.toString(shop);
            var ledger=publication.ledger;
            verifyLedger(ledger,shopId,metadata.path("ledgerHash").asText());
            if (!publication.sourceHash.equals(ledger.at("/binding/reportHash").asText()) ||
                    !publication.sourceCheckpoint.equals(ledger.at("/binding/checkpointId").asText()))
                throw error("CONTRIBUTION_SOURCE_ANCHOR_MISMATCH",422);
            var view=project(ledger,metadata,task,shopId,historical);
            for (String field:CONSISTENCY) {
                if (consistency.containsKey(field) && !view.path(field).asText().equals(consistency.get(field)))
                    throw error("CONTRIBUTION_CONSISTENCY_MISMATCH",409);
            }
            verifyCheckpoint(task,source);
            var latest=reviews.contributionAuthority(task,shop);
            if (!source.equals(latest.path("source")) ||
                    (!historical && !authority.path("current").equals(latest.path("current"))) ||
                    historical==pointers.isCurrent(connection,shop,publication.id))
                throw error("STALE_REPORT",409);
            if (lifecycle) view.put("contributionStatus","CONTRIBUTION_PUBLISHED");
            if (ledger.at("/binding/financialEvidenceBundleHash").isTextual()) {
                view.put("publicationId",publication.id.toString());
                view.put("financialEvidenceBundleHash",ledger.at("/binding/financialEvidenceBundleHash").asText());
                view.put("lineAllocationHash",ledger.at("/binding/lineAllocationHash").asText());
            }
            return view;
        } catch (SQLException failure) {
            throw error("CONTRIBUTION_DATABASE_UNAVAILABLE",503);
        }
    }

    private JsonNode lifecycleStatus(Connection connection,UUID task,long shop,JsonNode authority) throws SQLException {
        String status="CONTRIBUTION_PENDING";
        String reason=null;
        String sql="SELECT state,error_code FROM contribution.contribution_publication_job WHERE task_id=? AND shop_id=? "
                +"AND report_hash=? AND checkpoint_id=?::uuid";
        try (var query=connection.prepareStatement(sql)) {
            query.setQueryTimeout(3);
            query.setObject(1,task);
            query.setLong(2,shop);
            query.setString(3,authority.at("/source/reportHash").asText());
            query.setString(4,authority.at("/source/checkpointId").asText());
            try (var result=query.executeQuery()) {
                if (result.next()) {
                    String state=result.getString("state");
                    if ("PUBLISHED".equals(state)) throw error("STALE_REPORT",409);
                    if (!"DISCOVERED".equals(state))
                        status="CONTRIBUTION_"+("READY".equals(state)?"BUILDING":state);
                    reason=result.getString("error_code");
                }
            }
        }
        if (!authority.path("source").equals(reviews.contributionAuthority(task,shop).path("source")))
            throw error("STALE_REPORT",409);
        return MerchantLedger.JSON.createObjectNode().put("contractVersion",MODEL).put("scope",SCOPE)
                .put("taskId",task.toString()).put("shopId",Long.toString(shop)).put("historical",false)
                .put("contributionStatus",status).put("reason",reason);
    }

    static void verifyLedger(JsonNode ledger,String shopId,String expectedHash) {
        if (!ledger.isObject() || !LEDGER.equals(ledger.path("contractVersion").asText()) ||
                !SCOPE.equals(ledger.path("scope").asText()) || !shopId.equals(ledger.at("/binding/shopId").asText()))
            throw error("CONTRIBUTION_SOURCE_INVALID",422);
        var payload=((ObjectNode)ledger).deepCopy();
        JsonNode ledgerHash=payload.remove("ledgerHash");
        if (ledgerHash==null || !ledgerHash.asText().equals(expectedHash) || !digest(payload).equals(expectedHash))
            throw error("CONTRIBUTION_LEDGER_MISMATCH",422);
    }

    static ObjectNode project(JsonNode ledger,JsonNode publication,UUID task,String shop,boolean historical) {
        var view=MerchantLedger.JSON.createObjectNode().put("contractVersion",MODEL).put("scope",SCOPE)
                .put("taskId",task.toString()).put("shopId",shop).put("historical",historical)
                .put("status",historical?"HISTORICAL":"CURRENT")
                .put("ledgerVersion",LEDGER).put("ledgerHash",ledger.path("ledgerHash").asText())
                .put("realEffectEvidenceStatus","NOT_ESTABLISHED").put("profitabilityEvidenceStatus","NOT_ESTABLISHED")
                .put("accountingNotice","CONTRIBUTION_MARGIN_IS_NOT_NET_PROFIT");
        for (String field:List.of("reportHash","reportVersion","checkpointId","reviewVersion","generatedAt","insight"))
            view.set(field,publication.path(field));
        view.put("sourceLedgerReportHash",ledger.at("/binding/reportHash").asText());
        view.put("sourceLedgerCheckpointId",ledger.at("/binding/checkpointId").asText());
        for (var entry:Map.of("previousWindow","previous","currentWindow","current").entrySet()) {
            var window=view.putObject(entry.getKey());
            window.set("dates",ledger.path("binding").path("windows").get(entry.getValue().equals("previous")?0:1));
            var totals=ledger.path("windows").path(entry.getValue());
            for (String field:METRICS) window.set(field,totals.path(field));
            boolean missing=totals.path("totalCOGS").isNull();
            window.put("cogsCoverageStatus",missing?"COGS_MISSING":"COMPLETE");
            window.put("evidenceStatus",missing?"PARTIAL_COGS_MISSING":"RECONCILED_SYNTHETIC");
            window.put("refundReconciliationStatus","RECONCILED_SYNTHETIC");
        }
        return view;
    }

    private void verifyCheckpoint(UUID task,JsonNode source) {
        verifyCheckpoint(http,checkpointOrigin,checkpointVerify,task,source);
    }

    static void verifyCheckpoint(HttpClient http,String checkpointOrigin,String checkpointVerify,UUID task,JsonNode source) {
        try {
            String run=UUID.fromString(source.path("runId").asText()).toString();
            String checkpoint=UUID.fromString(source.path("checkpointId").asText()).toString();
            var call=HttpRequest.newBuilder(URI.create(checkpointOrigin+"/checkpoint/"+run+"/"+checkpoint))
                    .timeout(Duration.ofSeconds(3)).header("X-Checkpoint-Verify",checkpointVerify).GET().build();
            var resp=http.send(call,HttpResponse.BodyHandlers.ofInputStream());
            try (var input=resp.body()) {
                if (resp.statusCode()!=200) throw error("CONTRIBUTION_CHECKPOINT_UNAVAILABLE",503);
                byte[] raw=input.readNBytes(16385);
                if (raw.length>16384) throw error("CONTRIBUTION_CHECKPOINT_INVALID",422);
                var proof=MerchantLedger.json(new String(raw,StandardCharsets.UTF_8));
                if (!task.toString().equals(proof.path("task_id").asText()) ||
                        !run.equals(proof.path("run_id").asText()) ||
                        !source.path("reportHash").equals(proof.path("report_hash")) ||
                        !source.path("generationId").equals(proof.path("generation_id")) ||
                        source.path("fence").asLong(-1)!=proof.path("fence").asLong(-2))
                    throw error("CONTRIBUTION_CHECKPOINT_INVALID",422);
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw error("CONTRIBUTION_CHECKPOINT_UNAVAILABLE",503);
        } catch (IOException failure) {
            throw error("CONTRIBUTION_CHECKPOINT_UNAVAILABLE",503);
        } catch (IllegalArgumentException invalid) {
            throw error("CONTRIBUTION_CHECKPOINT_INVALID",422);
        }
    }

    static String digest(JsonNode node) {
        return MerchantLedger.hex(MerchantLedger.hash(canonical(node).getBytes(StandardCharsets.UTF_8)));
    }

    static String canonical(JsonNode node) {
        if (node.isObject()) {
            var fields=new TreeMap<String,JsonNode>();
            node.fields().forEachRemaining(e->fields.put(e.getKey(),e.getValue()));
            var parts=new java.util.StringJoiner(",","{","}");
            fields.forEach((name,value)->parts.add(MerchantLedger.JSON.getNodeFactory().textNode(name)+"\u003a"+canonical(value)));
            return parts.toString();
        }
        if (node.isArray()) {
            var parts=new java.util.StringJoiner(",","[","]");
            node.forEach(value->parts.add(canonical(value)));
            return parts.toString();
        }
        return node.toString();
    }

    static CommonException error(String code,int status) { return new CommonException(code,status); }
}
