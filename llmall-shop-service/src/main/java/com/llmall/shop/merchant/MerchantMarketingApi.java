package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.llmall.api.agent.MerchantToolRequest;
import com.llmall.common.exception.CommonException;
import com.llmall.common.utils.UserContext;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.core.env.Environment;
import org.springframework.web.bind.annotation.*;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Types;
import java.time.Duration;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.UUID;
import javax.sql.DataSource;

@RestController
@RequestMapping("/merchant-agent")
@ConditionalOnProperty(name={"llmall.merchant-agent.api-enabled","llmall.merchant-agent.marketing-enabled"},havingValue="true")
public final class MerchantMarketingApi {
    private static final String PREFIX="llmall.merchant-agent.";
    private static final int MAX_PLAN_BYTES=1048576;
    private final MerchantLedger ledger;
    private final MerchantAccess.Shops access;
    private final DataSource memberships;
    private final String origin;
    private final String token;
    private final String marketingModelMode;
    private final boolean campaignPublicationEnabled;
    private final HttpClient http=HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(1))
            .followRedirects(HttpClient.Redirect.NEVER).build();

    MerchantMarketingApi(MerchantLedger ledger,MerchantAccess.Shops access,Environment env,DataSource memberships) {
        this.ledger=ledger;
        this.access=access;
        this.memberships=memberships;
        origin=MerchantDomainRead.checkpointOrigin(env,env.getRequiredProperty(PREFIX+"marketing-origin"));
        token=MerchantToolRequest.checkSecret(env.getRequiredProperty(PREFIX+"marketing-plan-token"));
        marketingModelMode=env.getProperty(PREFIX+"marketing-model-mode","DISABLED");
        campaignPublicationEnabled=env.getProperty(PREFIX+"next56-isolated-campaign-enabled",Boolean.class,false);
        if(campaignPublicationEnabled && (!MerchantDomainRead.wp15Linux(env)
                || !env.getProperty("spring.datasource.url","").matches(
                        "jdbc:mysql://mysql-fixture:3306/llmall-shop(?:\\?[^#]+)?")))
            throw new IllegalArgumentException("NEXT56 campaign publication requires the isolated MySQL fixture");
        if(!List.of("DISABLED","REPLAY").contains(marketingModelMode))
            throw new IllegalArgumentException("Marketing model mode must be DISABLED or REPLAY");
    }

    @GetMapping("/tasks/{task}/proposals")
    public JsonNode view(@PathVariable UUID task) {
        Scope scope=scope();
        JsonNode source=source(task,scope);
        if(source.path("datasetHash").isNull())return empty("COLLECT_EVIDENCE");
        JsonNode portfolio=portfolio(task,scope);
        return portfolio==null?empty("NOT_GENERATED"):portfolio;
    }

    @PostMapping("/tasks/{task}/proposals")
    public JsonNode create(@PathVariable UUID task,@RequestHeader("Idempotency-Key") UUID key,@RequestBody JsonNode body) {
        if(!body.isObject()||!body.isEmpty())throw error("MARKETING_REQUEST_INVALID",400);
        checkKey(key);
        Scope scope=scope();
        JsonNode source=source(task,scope);
        if(source.path("datasetHash").isNull())return empty("LEGACY_SIGNAL_EXTENSION_UNAVAILABLE");
        if(!source.path("merchantId").asText().equals(Long.toString(scope.actor())))throw error("MARKETING_NOT_FOUND",404);
        JsonNode plan=null;
        if(portfolio(task,scope)==null){
            plan=prepare(source);
            String planStatus=plan.path("status").asText();
            if(List.of("DATA_REPAIR","LEGACY_SIGNAL_EXTENSION_UNAVAILABLE").contains(planStatus))
                return empty(planStatus);
            MerchantProposalEligibilityGuard.beforePersistence(plan,source);
            MerchantMarketingReplayRules.review(plan,marketingModelMode);
        }
        Scope current=scope();
        return write(current,key,command("CREATE",task,body),source,plan,task);
    }

    JsonNode copilotPreview(UUID task) {
        Scope scope = scope();
        JsonNode source = source(task, scope);
        if (!source.path("merchantId").asText().equals(Long.toString(scope.actor()))
                || source.path("datasetHash").isNull()) throw error("MARKETING_NOT_FOUND",404);
        JsonNode plan = prepare(source);
        MerchantProposalEligibilityGuard.beforePersistence(plan, source);
        MerchantMarketingReplayRules.review(plan, marketingModelMode);
        return plan;
    }

    JsonNode copilotConfirm(UUID task, UUID key, String shopId, JsonNode candidatePlan, ObjectNode terms) {
        checkKey(key);
        Scope scope = scope();
        JsonNode source = source(task, scope);
        ObjectNode plan = candidatePlan.deepCopy();
        MerchantProposalEligibilityGuard.beforePersistence(plan, source);
        MerchantMarketingReplayRules.review(plan, marketingModelMode);
        for (JsonNode candidate : plan.path("proposals")) {
            if (shopId.equals(candidate.path("shopId").asText()) || !"WAITING_APPROVAL".equals(candidate.path("status").asText())) continue;
            ((ObjectNode) candidate).put("status", "NO_PROPOSAL");
            ((ObjectNode) candidate.path("eligibilityGuard")).put("eligible", false).put("decision", "NO_PROPOSAL");
            ((ObjectNode) candidate.path("budget")).put("candidateAllocationCents", 0);
        }
        for (JsonNode candidate : plan.path("proposals")) {
            if (!shopId.equals(candidate.path("shopId").asText())) continue;
            MerchantProposalEligibilityGuard.beforeOwnerAction(candidate);
            ((ObjectNode) candidate).set("copilotTerms", terms);
            CopilotCampaignTerms.validate(candidate, plan.path("budget"));
            ObjectNode body = MerchantLedger.JSON.createObjectNode().put("copilotShop", shopId);
            body.set("copilotTerms", terms);
            JsonNode result = write(scope, key, command("CREATE", task, body), source, plan, task);
            for (JsonNode row : result.path("proposals"))
                if (shopId.equals(row.path("shopId").asText())) {
                    JsonNode stored = row.at("/content/copilotTerms");
                    if (stored.isObject()
                            && stored.path("budgetCents").asLong(-1) == terms.path("budgetCents").asLong()
                            && stored.path("discountCents").asLong(-1) == terms.path("discountCents").asLong()
                            && stored.path("costCents").asLong(-1) == terms.path("costCents").asLong()
                            && stored.path("quantity").asLong(-1) == terms.path("quantity").asLong()) return row;
                    throw error("COPILOT_PROPOSAL_ALREADY_SUBMITTED",409);
                }
        }
        throw error("COPILOT_DRAFT_UNAVAILABLE",422);
    }

    @PostMapping("/proposals/{proposal}/decision")
    public JsonNode decision(@PathVariable UUID proposal,@RequestHeader("Idempotency-Key") UUID key,@RequestBody JsonNode body) {
        return decision(proposal,key,body,false);
    }

    JsonNode decision(UUID proposal,UUID key,JsonNode body,boolean fromCopilot) {
        if(!body.isObject()||!body.path("acknowledged").isBoolean()||!body.path("acknowledged").booleanValue())
            throw error("SIMULATION_ACKNOWLEDGEMENT_REQUIRED",400);
        String decision=body.path("decision").asText();
        if("APPROVE".equals(decision)){
            if(body.size()!=3)throw error("MARKETING_REQUEST_INVALID",400);
        }else if("REJECT".equals(decision)){
            JsonNode reason=body.path("reason");
            if(body.size()!=4||!reason.isTextual()||reason.asText().isBlank()||reason.asText().length()>400
                ||reason.asText().codePoints().anyMatch(Character::isISOControl))throw error("REJECTION_REASON_REQUIRED",400);
        }else throw error("MARKETING_REQUEST_INVALID",400);
        return change("DECIDE",proposal,key,body,fromCopilot);
    }

    @PostMapping("/proposals/{proposal}/simulate")
    public JsonNode simulate(@PathVariable UUID proposal,@RequestHeader("Idempotency-Key") UUID key,@RequestBody JsonNode body) {
        return simulate(proposal,key,body,false);
    }

    JsonNode simulate(UUID proposal,UUID key,JsonNode body,boolean fromCopilot) {
        if(!body.isObject()||body.size()!=1)throw error("MARKETING_REQUEST_INVALID",400);
        return change("SIMULATE",proposal,key,body,fromCopilot);
    }

    boolean isolatedPublicationEnabled() {
        return campaignPublicationEnabled;
    }

    @PostMapping("/proposals/{proposal}/synthetic-campaign")
    public JsonNode publishCampaign(@PathVariable UUID proposal,@RequestBody JsonNode body) {
        return publishCampaign(proposal, body, false);
    }

    JsonNode publishCampaign(UUID proposal, JsonNode body, boolean fromCopilot) {
        if(!campaignPublicationEnabled)throw error("MARKETING_NOT_FOUND",404);
        if(!body.isObject()||body.size()!=1||!body.path("version").isInt()||body.path("version").intValue()<=0)
            throw error("MARKETING_REQUEST_INVALID",400);
        Scope scope=scope();
        try(Connection transaction=ledger.marketingConnection()){
            transaction.setAutoCommit(false);
            JsonNode target=query(transaction,"SELECT ops.marketing_lock(?,?,?,?)",
                    scope.actor(),proposal,proposal,scope.shops());
            if(target==null)throw error("MARKETING_NOT_FOUND",404);
            if (target.path("content").has("copilotTerms") && !fromCopilot)
                throw error("COPILOT_RESUME_REQUIRED",409);
            long shop=Long.parseLong(target.path("shopId").asText());
            if(!scope.ownerIds().contains(shop))throw error("OWNER_REQUIRED",403);
            UUID task=UUID.fromString(target.path("taskId").asText());
            JsonNode portfolio=query(transaction,"SELECT ops.marketing_view(?,?,?,?,?)",
                    task,scope.actor(),scope.shops(),scope.managed(),scope.owners());
            if(portfolio==null)throw error("MARKETING_NOT_FOUND",404);
            for(JsonNode row:portfolio.path("proposals")){
                if(!proposal.toString().equals(row.path("proposalId").asText()))continue;
                if(!target.path("proposalContentHash").equals(row.path("proposalContentHash")))
                    throw error("CAMPAIGN_PUBLICATION_CONFLICT",409);
                MerchantProposalEligibilityGuard.beforeOwnerAction(target.path("content"));
                CopilotCampaignTerms.validate(target.path("content"),target.path("budget"));
                IsolatedCampaignPublisher.Plan plan=IsolatedCampaignPublisher.plan(
                        proposal,body.path("version").intValue(),row,LocalDateTime.now().withNano(0));
                try(Connection authority=memberships.getConnection()){
                    authority.setAutoCommit(false);
                    try{
                        lockMemberships(authority,scope.actor(),shop,target.path("shops"));
                        ObjectNode receipt=IsolatedCampaignPublisher.publish(authority,proposal,plan);
                        receipt.set("taskBinding", campaignTaskBinding(portfolio, row, task));
                        receipt.put("campaignId", receipt.path("voucherId").asText());
                        authority.commit();
                        return receipt;
                    }catch(SQLException|RuntimeException failed){
                        authority.rollback();
                        throw failed;
                    }
                }
            }
            throw error("MARKETING_NOT_FOUND",404);
        }catch(SQLException e){throw sqlError(e);}
    }

    @GetMapping("/proposals/{proposal}/synthetic-campaign")
    public JsonNode campaignResults(@PathVariable UUID proposal) {
        if(!campaignPublicationEnabled)throw error("MARKETING_NOT_FOUND",404);
        Scope scope=scope();
        JsonNode target=query("SELECT ops.marketing_target(?,?,?)",proposal,scope.actor(),scope.shops());
        if(target==null)throw error("MARKETING_NOT_FOUND",404);
        long shop=Long.parseLong(target.path("shopId").asText());
        if(!scope.ownerIds().contains(shop))throw error("OWNER_REQUIRED",403);
        UUID task=UUID.fromString(target.path("taskId").asText());
        JsonNode portfolio=portfolio(task,scope);
        if(portfolio==null)throw error("MARKETING_NOT_FOUND",404);
        JsonNode proposalRow=null;
        for(JsonNode row:portfolio.path("proposals")){
            if(proposal.toString().equals(row.path("proposalId").asText()))proposalRow=row;
        }
        if(proposalRow==null || !target.path("proposalContentHash").equals(proposalRow.path("proposalContentHash")))
            throw error("MARKETING_NOT_FOUND",404);
        ObjectNode observations;
        try(Connection authority=memberships.getConnection()){
            authority.setAutoCommit(false);
            lockMemberships(authority,scope.actor(),shop,target.path("shops"));
            observations=IsolatedCampaignPublisher.observe(authority,proposal,shop,
                    target.path("proposalContentHash").asText());
            observations.set("taskBinding", campaignTaskBinding(portfolio, proposalRow, task));
            authority.rollback();
        }catch(SQLException e){throw sqlError(e);}
        return brokerReply(HttpRequest.newBuilder(URI.create(origin+"/campaign-evaluation")).timeout(Duration.ofSeconds(8))
                .header("x-marketing-plan",token).header("Content-Type","application/json")
                .POST(HttpRequest.BodyPublishers.ofString(observations.toString())).build());
    }

    private static ObjectNode campaignTaskBinding(JsonNode portfolio, JsonNode row, UUID task) {
        JsonNode source=portfolio.path("source");
        String approved=null;
        String executed=null;
        for(JsonNode event:row.path("audit")){
            if("SIMULATED_APPROVED".equals(event.path("eventType").asText())
                    && "OWNER".equals(event.path("actorRole").asText()))approved=event.path("eventId").asText();
            if("SIMULATED_EXECUTION_RECORDED".equals(event.path("eventType").asText()))
                executed=event.at("/details/approvalDecisionId").asText();
        }
        if(!task.toString().equals(source.path("taskId").asText()) || approved==null || !approved.equals(executed))
            throw error("CAMPAIGN_PUBLICATION_CONFLICT",409);
        try {
            return MerchantLedger.JSON.createObjectNode()
                    .put("taskId", task.toString())
                    .put("runId", UUID.fromString(source.path("runId").asText()).toString())
                    .put("reportId", UUID.fromString(source.path("checkpointId").asText()).toString())
                    .put("ownerDecisionId", UUID.fromString(approved).toString());
        } catch(IllegalArgumentException invalid) {
            throw error("CAMPAIGN_PUBLICATION_CONFLICT",409);
        }
    }

    private JsonNode change(String action,UUID proposal,UUID key,JsonNode body,boolean fromCopilot) {
        checkKey(key);
        if(!body.path("version").isInt()||body.path("version").intValue()<=0)throw error("MARKETING_REQUEST_INVALID",400);
        Scope scope=scope();
        JsonNode target=query("SELECT ops.marketing_target(?,?,?)",proposal,scope.actor(),scope.shops());
        if(target==null)throw error("MARKETING_NOT_FOUND",404);
        if (target.path("content").has("copilotTerms") && !fromCopilot) throw error("COPILOT_RESUME_REQUIRED",409);
        long shop=Long.parseLong(target.path("shopId").asText());
        if(!scope.ownerIds().contains(shop))throw error("OWNER_REQUIRED",403);
        ObjectNode payload=MerchantLedger.JSON.createObjectNode();
        payload.set("proposalContentHash",target.path("proposalContentHash"));
        boolean needsEligibility=!"REJECT".equals(body.path("decision").asText());
        if(needsEligibility){
            MerchantProposalEligibilityGuard.beforeOwnerAction(target.path("content"));
            payload.set("validation",CopilotCampaignTerms.validate(target.path("content"),target.path("budget")));
        }
        try(Connection transaction=ledger.marketingConnection()){
            transaction.setAutoCommit(false);
            JsonNode locked=query(transaction,"SELECT ops.marketing_lock(?,?,?,?)",scope.actor(),key,proposal,scope.shops());
            if(needsEligibility)MerchantProposalEligibilityGuard.beforeOwnerAction(locked.path("content"));
            try(Connection authority=memberships.getConnection()){
                authority.setAutoCommit(false);
                lockMemberships(authority,scope.actor(),shop,locked.path("shops"));
                JsonNode receipt=persist(transaction,scope,key,command(action,proposal,body),null,payload,proposal);
                transaction.commit();
                return receipt;
            }
        }catch(SQLException e){throw sqlError(e);}
    }

    static void lockMemberships(Connection connection,long actor,long target,JsonNode shops) throws SQLException {
        int size=shops.size();
        if(!shops.isArray()||size<1||size>3)throw error("MARKETING_NOT_FOUND",404);
        String in=String.join(",",Collections.nCopies(size,"?"));
        try(PreparedStatement q=connection.prepareStatement("SELECT shop_id,role FROM shop_staff WHERE user_id=? "+
                "AND shop_id IN ("+in+") ORDER BY shop_id FOR SHARE NOWAIT")){
            q.setLong(1,actor);
            q.setQueryTimeout(2);
            for(int i=0;i<size;i++)q.setLong(i+2,Long.parseLong(shops.get(i).asText()));
            try(ResultSet rs=q.executeQuery()){
                int found=0;
                boolean ownsTarget=false;
                while(rs.next()){
                    String role=rs.getString("role");
                    if(!"OWNER".equals(role)&&!"MANAGER".equals(role))throw error("MARKETING_NOT_FOUND",404);
                    if(rs.getLong("shop_id")==target)ownsTarget="OWNER".equals(role);
                    found++;
                }
                if(found!=size)throw error("MARKETING_NOT_FOUND",404);
                if(!ownsTarget)throw error("OWNER_REQUIRED",403);
            }
        }
    }

    private JsonNode write(Scope scope,UUID key,JsonNode body,JsonNode source,JsonNode payload,UUID id) {
        try(Connection c=ledger.marketingConnection()){
            return persist(c,scope,key,body,source,payload,id);
        }catch(SQLException e){throw sqlError(e);}
    }

    private JsonNode persist(Connection c,Scope scope,UUID key,JsonNode body,JsonNode source,JsonNode payload,UUID id) throws SQLException {
        JsonNode receipt=query(c,"SELECT ops.marketing_write(?, ?, ?::jsonb, ?, ?, ?::jsonb, ?::jsonb, ?)",
                scope.actor(),key,body,scope.shops(),scope.owners(),source,payload,id);
        if(receipt==null)throw error("MARKETING_LEDGER_UNAVAILABLE",503);
        receipt.path("proposals").forEach(node->{
            ObjectNode row=(ObjectNode)node;
            row.put("canDecide",scope.ownerIds().contains(Long.parseLong(row.path("shopId").asText())));
        });
        return receipt;
    }

    private JsonNode source(UUID task,Scope scope) {
        JsonNode source=query("SELECT ops.marketing_source(?,?,?,?)",task,scope.actor(),scope.shops(),scope.managed());
        if(source==null)throw error("MARKETING_NOT_FOUND",404);
        return source;
    }

    private JsonNode portfolio(UUID task,Scope scope) {
        return query("SELECT ops.marketing_view(?,?,?,?,?)",task,scope.actor(),scope.shops(),scope.managed(),scope.owners());
    }

    private JsonNode prepare(JsonNode source) {
        try{
            URI uri=URI.create(origin+"/marketing/"+UUID.fromString(source.path("runId").asText())+"/"
                    +UUID.fromString(source.path("checkpointId").asText()));
            return brokerReply(HttpRequest.newBuilder(uri).timeout(Duration.ofSeconds(14))
                    .header("x-marketing-plan",token)
                    .header("x-published-report",source.path("reportHash").asText())
                    .header("x-marketing-dataset",source.path("datasetHash").asText())
                    .POST(HttpRequest.BodyPublishers.noBody()).build());
        }catch(IllegalArgumentException invalid){throw error("MARKETING_PLAN_UNAVAILABLE",503);}
    }

    private JsonNode brokerReply(HttpRequest request) {
        try{
            HttpResponse<java.io.InputStream> reply=http.send(request,HttpResponse.BodyHandlers.ofInputStream());
            try(var stream=reply.body()){
                if(reply.statusCode()!=200)throw error("MARKETING_PUBLICATION_UNVERIFIED",422);
                byte[] bytes=stream.readNBytes(MAX_PLAN_BYTES+1);
                if(bytes.length>MAX_PLAN_BYTES)throw error("MARKETING_PLAN_TOO_LARGE",422);
                return MerchantLedger.json(new String(bytes,StandardCharsets.UTF_8));
            }
        }catch(InterruptedException e){
            Thread.currentThread().interrupt();
            throw error("MARKETING_PLAN_UNAVAILABLE",503);
        }catch(IOException|IllegalArgumentException e){
            throw error("MARKETING_PLAN_UNAVAILABLE",503);
        }
    }

    private Scope scope() {
        Long user=UserContext.getUser();
        if(user==null||user<=0)throw error("MERCHANT_SESSION_REQUIRED",401);
        List<Long> shops=new ArrayList<>(), owners=new ArrayList<>(), managed=new ArrayList<>();
        for(var row:access.allowed(user)){
            long id=Long.parseLong(row.get("shopId"));
            String role=access.role(user,id);
            if("OWNER".equals(role))owners.add(id);
            if("MANAGER".equals(role))managed.add(id);
            shops.add(id);
        }
        return new Scope(user,shops.toArray(Long[]::new),owners.toArray(Long[]::new),managed.toArray(Long[]::new));
    }

    private JsonNode query(String sql,Object... args) {
        try(Connection c=ledger.marketingConnection()){
            return query(c,sql,args);
        }catch(SQLException e){throw sqlError(e);}
    }

    private static JsonNode query(Connection c,String sql,Object... args) throws SQLException {
        try(PreparedStatement q=c.prepareStatement(sql)){
            q.setQueryTimeout(8);
            for(int index=0;index<args.length;index++){
                Object value=args[index];
                int param=index+1;
                if(value instanceof JsonNode)q.setString(param,value.toString());
                else if(value instanceof Long[])q.setArray(param,c.createArrayOf("bigint",(Long[])value));
                else if(value==null)q.setNull(param,Types.VARCHAR);
                else q.setObject(param,value);
            }
            try(ResultSet rows=q.executeQuery()){
                if(!rows.next())return null;
                String body=rows.getString(1);
                return body==null?null:MerchantLedger.json(body);
            }
        }
    }

    private static CommonException sqlError(SQLException e) {
        switch(e.getSQLState()==null?"":e.getSQLState()){
            case "02000": return error("MARKETING_NOT_FOUND",404);
            case "42501": return error("OWNER_REQUIRED",403);
            case "23505": return error("IDEMPOTENCY_CONFLICT",409);
            case "P5301": return error("SIMULATION_STATE_CONFLICT",409);
            case "P5302": return error("SIMULATED_BUDGET_INSUFFICIENT",409);
            case "22023":
            case "23514":
            case "23502": return error("MARKETING_REQUEST_INVALID",422);
            default: return error("MARKETING_LEDGER_UNAVAILABLE",503);
        }
    }

    private static ObjectNode command(String action,UUID id,JsonNode body) {
        ObjectNode result=body.deepCopy();
        return result.put("action",action).put("id",id.toString());
    }

    private static JsonNode empty(String status) {
        ObjectNode result=MerchantLedger.JSON.createObjectNode().put("status",status);
        result.putArray("proposals");
        return result;
    }

    private static void checkKey(UUID key) {
        if(key.version()!=7||key.variant()!=2)throw error("MARKETING_UUIDV7_REQUIRED",400);
    }

    private static CommonException error(String code,int status) {return new CommonException(code,status);}

    private static final class Scope {
        private final long actor;
        private final Long[] shops, owners, managed;
        Scope(long actor,Long[] shops,Long[] owners,Long[] managed){
            this.actor=actor;this.shops=shops;this.owners=owners;this.managed=managed;
        }
        long actor(){return actor;}
        Long[] shops(){return shops;}
        Long[] owners(){return owners;}
        Long[] managed(){return managed;}
        List<Long> ownerIds(){return List.of(owners);}
    }
}
