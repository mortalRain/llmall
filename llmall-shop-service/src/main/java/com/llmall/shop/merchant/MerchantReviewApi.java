package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.llmall.common.exception.CommonException;
import com.llmall.common.utils.UserContext;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.web.bind.annotation.*;
import org.springframework.core.env.Environment;
import org.springframework.http.CacheControl;
import org.springframework.http.ResponseEntity;
import com.llmall.api.agent.MerchantToolRequest;

import javax.sql.DataSource;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.sql.*;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.zip.GZIPInputStream;

@RestController
@RequestMapping("/merchant-agent/tasks/{task}/reviews/{shop}")
@ConditionalOnProperty(name={"llmall.merchant-agent.api-enabled","llmall.merchant-agent.marketing-enabled"},havingValue="true")
final class MerchantReviewApi {
    private static final String SIGNAL_CONTRACT = "business-signal-contract.v1";
    private static final int MAX_PROJECTION = 2_000_000;
    private static final Set<String> ACTIONS = Set.of(
            "CONFIRM_ISSUE", "DISPUTE_FINDING", "REQUEST_EVIDENCE", "DEFER_REVIEW");
    private final MerchantLedger ledger;
    private final MerchantAccess.Shops access;
    private final DataSource memberships;
    private final String previewOrigin, previewToken;
    private final HttpClient http=HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(1))
            .followRedirects(HttpClient.Redirect.NEVER).build();

    MerchantReviewApi(MerchantLedger ledger, MerchantAccess.Shops access, DataSource memberships, Environment env) {
        this.ledger = ledger;
        this.access = access;
        this.memberships = memberships;
        previewOrigin=MerchantDomainRead.checkpointOrigin(env,env.getRequiredProperty("llmall.merchant-agent.marketing-origin"));
        previewToken=MerchantToolRequest.checkSecret(env.getRequiredProperty("llmall.merchant-agent.marketing-plan-token"));
    }

    @GetMapping
    public JsonNode view(@PathVariable UUID task, @PathVariable long shop,
                         @RequestParam(required=false) Long before) {
        Scope scope = scope(shop);
        if (before != null && before <= 0) throw error("REVIEW_CURSOR_INVALID",400);
        var view = readView(task,shop,scope,before);
        view.put("canReview",List.of(scope.owners).contains(shop) && view.at("/source/datasetHash").isTextual());
        return view;
    }

    @GetMapping("/preview")
    public ResponseEntity<JsonNode> preview(@PathVariable UUID task,@PathVariable long shop) {
        return publishedAssessment(task,shop,false,null,null);
    }

    @GetMapping("/action-plans")
    public ResponseEntity<JsonNode> actionPlans(@PathVariable UUID task,@PathVariable long shop,
            @RequestParam(required=false) String signalCode,@RequestParam(required=false) Integer reviewVersion) {
        if ((signalCode==null)!=(reviewVersion==null) || (signalCode!=null &&
                (!signalCode.matches("[A-Z_]{1,80}") || reviewVersion<=0)))
            throw error("ACTION_PLAN_HISTORY_INVALID",400);
        return publishedAssessment(task,shop,true,signalCode,reviewVersion);
    }

    @PostMapping("/action-plans")
    public ResponseEntity<Void> rejectActionPlanWrite() {
        return ResponseEntity.status(405).allow(org.springframework.http.HttpMethod.GET).build();
    }

    @GetMapping("/discount-research")
    public ResponseEntity<JsonNode> discountResearch(@PathVariable UUID task,@PathVariable long shop) {
        return discountRead(task,shop,false);
    }

    @GetMapping("/discount-strategy")
    public ResponseEntity<JsonNode> discountStrategy(@PathVariable UUID task,@PathVariable long shop) {
        return discountRead(task,shop,true);
    }

    @org.springframework.web.bind.annotation.RequestMapping(value="/discount-strategy",method={
            org.springframework.web.bind.annotation.RequestMethod.POST,org.springframework.web.bind.annotation.RequestMethod.PUT,
            org.springframework.web.bind.annotation.RequestMethod.PATCH,org.springframework.web.bind.annotation.RequestMethod.DELETE})
    public ResponseEntity<Void> rejectDiscountStrategyWrite() {
        return ResponseEntity.status(405).allow(org.springframework.http.HttpMethod.GET).build();
    }

    @GetMapping("/discount-shadow")
    public ResponseEntity<JsonNode> discountShadow(@PathVariable UUID task,@PathVariable long shop) {
        var before=ownerResearchSource(task,shop);
        var source=before.path("source");
        if (!source.path("datasetHash").isTextual()) {
            var legacy=MerchantLedger.JSON.createObjectNode().put("contractVersion","discount-guardrail-shadow.v1")
                    .put("status","LEGACY_SIGNAL_EXTENSION_UNAVAILABLE");
            legacy.putArray("decisions");
            return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(legacy);
        }
        var result=fetchAssessment(shop,source,before.path("current"),"/discount-shadow/",null,"DISCOUNT_SHADOW");
        var after=ownerResearchSource(task,shop);
        if (!before.path("source").equals(after.path("source")) || !before.path("current").equals(after.path("current")))
            throw error("DISCOUNT_SHADOW_REVIEW_CHANGED",409);
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(result);
    }

    @org.springframework.web.bind.annotation.RequestMapping(value="/discount-shadow",method={
            org.springframework.web.bind.annotation.RequestMethod.POST,org.springframework.web.bind.annotation.RequestMethod.PUT,
            org.springframework.web.bind.annotation.RequestMethod.PATCH,org.springframework.web.bind.annotation.RequestMethod.DELETE})
    public ResponseEntity<Void> rejectDiscountShadowWrite() {
        return ResponseEntity.status(405).allow(org.springframework.http.HttpMethod.GET).build();
    }

    private ResponseEntity<JsonNode> discountRead(UUID task,long shop,boolean design) {
        var snapshot=ownerResearchSource(task,shop);
        var source=snapshot.path("source");
        if (!source.path("datasetHash").isTextual()) {
            var legacy=MerchantLedger.JSON.createObjectNode().put("contractVersion",design?"discount-strategy-preview.v1":"discount-cost-assessment.v1")
                    .put("taskId",task.toString()).put("shopId",Long.toString(shop))
                    .put("status","LEGACY_SIGNAL_EXTENSION_UNAVAILABLE");
            return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(legacy);
        }
        var errorPrefix=design?"DISCOUNT_STRATEGY":"DISCOUNT_RESEARCH";
        var result=fetchAssessment(shop,source,snapshot.path("current"),
                design?"/discount-strategy/":"/discount-research/",null,errorPrefix);
        var latest=ownerResearchSource(task,shop);
        if (!latest.path("source").equals(source) || !latest.path("current").equals(snapshot.path("current")))
            throw error(errorPrefix+"_REVIEW_CHANGED",409);
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(result);
    }

    @PostMapping("/discount-research")
    public ResponseEntity<Void> rejectDiscountResearchWrite() {
        return ResponseEntity.status(405).allow(org.springframework.http.HttpMethod.GET).build();
    }

    // Internal read authority shared with the synthetic economics adapter.
    ObjectNode contributionAuthority(UUID task,long shop) {
        return ownerResearchSource(task,shop);
    }

    private ObjectNode ownerResearchSource(UUID task,long shop) {
        Scope authority=scope(shop);
        var snapshot=readView(task,shop,authority,null);
        if (!List.of(authority.owners).contains(shop)) throw error("OWNER_REQUIRED",403);
        return snapshot;
    }

    private ResponseEntity<JsonNode> publishedAssessment(UUID task,long shop,boolean actionPlan,String signal,Integer version) {
        JsonNode snapshot=assessmentSource(task,shop,signal,version);
        JsonNode source=snapshot.path("source");
        JsonNode result;
        if (!source.path("datasetHash").isTextual()) {
            var legacy=MerchantLedger.JSON.createObjectNode()
                    .put("contractVersion",actionPlan?"merchant-action-plan.v1":"strategy-fit-preview.v1")
                    .put("status","LEGACY_SIGNAL_EXTENSION_UNAVAILABLE");
            if (actionPlan) legacy.put("taskId",task.toString()).put("shopId",Long.toString(shop)).put("view","CURRENT_REVIEW");
            legacy.putArray(actionPlan?"outcomes":"previews");
            result=legacy;
        } else {
            result=fetchAssessment(shop,source,snapshot.path("current"),
                    actionPlan?"/action-plans/":"/strategy-preview/",signal,actionPlan?"ACTION_PLAN":"STRATEGY_PREVIEW");
            var latest=assessmentSource(task,shop,signal,version);
            if (!latest.path("source").equals(source) || !latest.path("current").equals(snapshot.path("current")))
                throw error(actionPlan?"ACTION_PLAN_REVIEW_CHANGED":"STRATEGY_PREVIEW_REVIEW_CHANGED",409);
        }
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(result);
    }

    private JsonNode assessmentSource(UUID task,long shop,String signal,Integer version) {
        Scope user=scope(shop);
        if (version==null) return readView(task,shop,user,null);
        try (Connection db=ledger.marketingConnection()) {
            return required(query(db,"SELECT ops.merchant_review_version(?,?,?,?,?,?,?)",
                    task,shop,user.actor,user.shops,user.managed,signal,version));
        } catch (SQLException e) { throw sqlError(e); }
    }

    private ObjectNode readView(UUID task,long shop,Scope scope,Long before) {
        try (Connection db=ledger.marketingConnection()) {
            var view=(ObjectNode)required(query(db,"SELECT ops.merchant_review_view(?,?,?,?,?,?)",
                    task,shop,scope.actor,scope.shops,scope.managed,before));
            if(view.path("cursorRejected").asBoolean()) throw error("REVIEW_CURSOR_INVALID",400);
            return view;
        } catch(SQLException e) { throw sqlError(e); }
    }

    private JsonNode fetchAssessment(long shop,JsonNode source,JsonNode reviews,String route,String signal,String errorPrefix) {
        var payload=MerchantLedger.JSON.createObjectNode().put("shopId",Long.toString(shop));
        if (route.equals("/action-plans/")) payload.put("historySignal",signal);
        var current=payload.putArray("reviews");
        for (JsonNode row : reviews) {
            var item=current.addObject();
            for (String field : List.of("taskId","shopId","signalHash","signalCode","reportHash","checkpointId",
                    "reviewId","reviewVersion","reviewAction","reviewerId","evidenceRefs","signalContractVersion")) {
                item.set(field,row.path(field));
            }
        }
        try {
            var uri=URI.create(previewOrigin+route+UUID.fromString(source.path("runId").asText())
                    +"/"+UUID.fromString(source.path("checkpointId").asText()));
            var request=HttpRequest.newBuilder(uri).timeout(Duration.ofSeconds(8))
                    .header("Content-Type","application/json").header("x-marketing-plan",previewToken)
                    .header("x-published-report",source.path("reportHash").asText())
                    .header("x-marketing-dataset",source.path("datasetHash").asText())
                    .POST(HttpRequest.BodyPublishers.ofString(payload.toString(),StandardCharsets.UTF_8)).build();
            var reply=http.send(request,HttpResponse.BodyHandlers.ofInputStream());
            try(var stream=reply.body()) {
                if(reply.statusCode()!=200) throw error(errorPrefix+"_UNVERIFIED",422);
                byte[] bytes=stream.readNBytes(65_537);
                if(bytes.length>65_536) throw error(errorPrefix+"_UNVERIFIED",422);
                return MerchantLedger.json(new String(bytes,StandardCharsets.UTF_8));
            }
        }catch(InterruptedException e) {
            Thread.currentThread().interrupt();
            throw error(errorPrefix+"_UNAVAILABLE",503);
        }catch(IOException | IllegalArgumentException e) {
            throw error(errorPrefix+"_UNAVAILABLE",503);
        }
    }

    @PostMapping
    public JsonNode create(@PathVariable UUID task, @PathVariable long shop,
                           @RequestHeader("Idempotency-Key") UUID key, @RequestBody JsonNode request) {
        if (key.version()!=7 || key.variant()!=2 || !request.isObject() || request.size()!=5
                || !ACTIONS.contains(request.path("reviewAction").asText())
                || !request.path("reviewComment").isTextual() || request.path("reviewComment").asText().length()>800
                || request.path("reviewComment").asText().codePoints().anyMatch(c -> Character.isISOControl(c) && c!='\n')
                || !request.path("signalCode").asText().matches("[A-Z_]{1,80}")
                || !digest(request.path("signalHash")) || !digest(request.path("reportHash"))) {
            throw error("REVIEW_REQUEST_INVALID",400);
        }
        Scope scope = scope(shop);
        try (Connection db = ledger.marketingConnection()) {
            db.setAutoCommit(false);
            var source = required(query(db,"SELECT ops.merchant_review_source(?,?,?,?,?)",
                    task,shop,scope.actor,scope.shops,scope.managed));
            if (!List.of(scope.owners).contains(shop)) throw error("OWNER_REQUIRED",403);
            var anchor = anchor(source,request,shop);
            try (Connection authority = memberships.getConnection()) {
                authority.setAutoCommit(false);
                MerchantMarketingApi.lockMemberships(authority,scope.actor,shop,source.path("shops"));
                var result = required(query(db,"SELECT ops.merchant_review_write(?,?,?,?,?,?,?,?,?::jsonb,?::jsonb)",
                        task,shop,scope.actor,scope.shops,scope.managed,scope.owners,key,UUID.randomUUID(),request,anchor));
                db.commit();
                return result;
            }
        } catch (SQLException e) { throw sqlError(e); }
    }

    private static JsonNode anchor(JsonNode source,JsonNode request,long shop) {
        try {
            String artifact = source.path("artifact").textValue();
            if (artifact==null || !request.path("reportHash").equals(source.path("reportHash"))
                    || !MerchantLedger.hex(MerchantLedger.hash(artifact.getBytes(StandardCharsets.UTF_8)))
                            .equals(source.path("reportHash").asText())) {
                throw error("REVIEW_REPORT_MISMATCH",409);
            }
            var published = MerchantLedger.json(artifact).path("marketingEvidence");
            String encoded=published.path("payload").asText();
            if (!"gzip-base64".equals(published.path("encoding").asText()) || encoded.length()>205_000)
                throw error("REVIEW_SIGNAL_UNAVAILABLE",422);
            try (var stream=new GZIPInputStream(new ByteArrayInputStream(Base64.getDecoder().decode(encoded)))) {
                byte[] raw=stream.readNBytes(MAX_PROJECTION+1);
                if (raw.length>MAX_PROJECTION || !MerchantLedger.hex(MerchantLedger.hash(raw))
                        .equals(published.path("projectionSha256").asText()))
                    throw error("REVIEW_SIGNAL_UNAVAILABLE",422);
                var bundle=MerchantLedger.json(new String(raw,StandardCharsets.UTF_8)).path("businessSignals");
                if (!SIGNAL_CONTRACT.equals(bundle.path("contractVersion").asText()))
                    throw error("REVIEW_SIGNAL_UNAVAILABLE",422);
                for (JsonNode row : bundle.path("stores")) {
                    if (!Long.toString(shop).equals(row.at("/binding/shopId").asText())
                            || !request.path("signalHash").equals(row.path("signalSetHash"))) continue;
                    for (JsonNode signal : row.path("signals")) {
                        if (!signal.path("signalCode").equals(request.path("signalCode"))) continue;
                        var result=MerchantLedger.JSON.createObjectNode()
                                .put("signalContractVersion",SIGNAL_CONTRACT)
                                .put("reportHash",source.path("reportHash").asText())
                                .put("checkpointId",source.path("checkpointId").asText());
                        result.set("signalHash",row.path("signalSetHash"));
                        result.set("signalCode",signal.path("signalCode"));
                        result.set("evidenceRefs",signal.path("evidenceRefs"));
                        return result;
                    }
                }
            }
        } catch (IOException | IllegalArgumentException invalid) {
            throw error("REVIEW_SIGNAL_UNAVAILABLE",422);
        }
        throw error("REVIEW_SIGNAL_UNAVAILABLE",422);
    }

    private Scope scope(long shop) {
        Long actor = UserContext.getUser();
        if (actor==null || actor<=0) throw error("MERCHANT_SESSION_REQUIRED",401);
        List<Long> shops=new ArrayList<>(), managed=new ArrayList<>(), owners=new ArrayList<>();
        for (var row : access.allowed(actor)) {
            long id=Long.parseLong(row.get("shopId"));
            String role=access.role(actor,id);
            shops.add(id);
            if ("MANAGER".equals(role)) managed.add(id);
            if ("OWNER".equals(role)) owners.add(id);
        }
        if (!shops.contains(shop)) throw error("REVIEW_NOT_FOUND",404);
        return new Scope(actor,shops.toArray(Long[]::new),managed.toArray(Long[]::new),owners.toArray(Long[]::new));
    }

    private static JsonNode query(Connection db,String sql,Object... args) throws SQLException {
        try (PreparedStatement stmt=db.prepareStatement(sql)) {
            stmt.setQueryTimeout(5);
            for (int i=0; i<args.length; i++) {
                var value=args[i];
                if (value instanceof Long[]) stmt.setArray(i+1,db.createArrayOf("bigint",(Long[])value));
                else if (value instanceof JsonNode) stmt.setString(i+1,value.toString());
                else if (value==null) stmt.setNull(i+1,Types.BIGINT);
                else stmt.setObject(i+1,value);
            }
            try (var rows=stmt.executeQuery()) {
                return rows.next() && rows.getString(1)!=null ? MerchantLedger.json(rows.getString(1)) : null;
            }
        }
    }

    private static JsonNode required(JsonNode value) {
        if (value==null) throw error("REVIEW_NOT_FOUND",404);
        return value;
    }

    private static boolean digest(JsonNode value) {
        return value.isTextual() && value.textValue().matches("[a-f0-9]{64}");
    }

    private static CommonException sqlError(SQLException e) {
        String state=e.getSQLState();
        if ("02000".equals(state)) return error("REVIEW_NOT_FOUND",404);
        if ("42501".equals(state)) return error("OWNER_REQUIRED",403);
        if ("23505".equals(state)) return error("REVIEW_IDEMPOTENCY_CONFLICT",409);
        if ("22023".equals(state)) return error("REVIEW_BINDING_INVALID",422);
        if (e.getErrorCode()==3572 || "55P03".equals(state)) return error("REVIEW_LOCK_BUSY",409);
        return error("REVIEW_UNAVAILABLE",503);
    }

    private static CommonException error(String message,int status) { return new CommonException(message,status); }

    private static final class Scope {
        final long actor;
        final Long[] shops, managed, owners;
        Scope(long actor,Long[] shops,Long[] managed,Long[] owners) {
            this.actor=actor;
            this.shops=shops;
            this.managed=managed;
            this.owners=owners;
        }
    }
}
