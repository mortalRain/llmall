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
import java.time.Duration;
import java.nio.ByteBuffer;
import java.util.HashSet;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.locks.ReentrantLock;

@RestController
@RequestMapping("/merchant-agent/copilot/conversations")
@ConditionalOnProperty(name={"llmall.merchant-agent.api-enabled", "llmall.merchant-agent.marketing-enabled",
        "llmall.merchant-agent.copilot-enabled"}, havingValue="true")
final class MerchantCopilotApi {
    private static final String PREFIX = "llmall.merchant-agent.";
    private static final int WIRE_LIMIT = 4 * 1024 * 1024;
    private final MerchantAccess.Shops access;
    private final MerchantApi tasks;
    private final MerchantMarketingApi marketing;
    private final URI broker;
    private final String token;
    private final Set<String> fixtureShops;
    private final ReentrantLock[] dispatchLocks = java.util.stream.IntStream.range(0, 64)
            .mapToObj(ignored -> new ReentrantLock()).toArray(ReentrantLock[]::new);
    private final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(2))
            .followRedirects(HttpClient.Redirect.NEVER).build();

    MerchantCopilotApi(MerchantAccess.Shops access, MerchantApi tasks, MerchantMarketingApi marketing, Environment env) {
        this.access = access;
        this.tasks = tasks;
        this.marketing = marketing;
        if (!MerchantDomainRead.wp15Linux(env)) throw new IllegalArgumentException("Copilot requires isolated execution");
        broker = URI.create(MerchantDomainRead.checkpointOrigin(env, env.getRequiredProperty(PREFIX+"marketing-origin"))+"/copilot");
        token = MerchantToolRequest.checkSecret(env.getRequiredProperty(PREFIX+"marketing-plan-token"));
        fixtureShops = Set.of(env.getRequiredProperty(PREFIX+"marketing-fixture-shops").split(","));
    }

    @GetMapping
    public JsonNode list() { return call(command("LIST", null)); }

    @PostMapping
    public JsonNode create(@RequestBody JsonNode body) {
        var request = command("CREATE", null);
        JsonNode shops = body.path("shopIds");
        if (body.size()!=1 || !shops.isArray() || shops.isEmpty() || shops.size()>3)
            throw error("COPILOT_SELECT_ONE_TO_THREE_SHOPS",400);
        Set<String> unique = new HashSet<>();
        for (JsonNode shop : shops) {
            if (!shop.isTextual() || !unique.add(shop.textValue())) throw error("COPILOT_SHOP_INVALID",400);
            requireShop(request, shop.textValue());
        }
        request.set("shopIds", shops);
        return publicView(call(request));
    }

    @GetMapping("/{id}")
    public JsonNode get(@PathVariable UUID id) { return publicView(call(command("GET", id))); }

    @PostMapping("/{id}/messages")
    public JsonNode message(@PathVariable UUID id, @RequestBody JsonNode body) {
        String value = boundedText(body.path("text"), 400);
        if (body.size()!=2) throw error("COPILOT_REQUEST_INVALID",400);
        return turn(id, messageId(body), "text", value, null, null);
    }

    @PostMapping("/{id}/actions")
    public JsonNode action(@PathVariable UUID id, @RequestBody JsonNode body) {
        String action = body.path("action").asText();
        JsonNode binding = body.path("binding");
        boolean bound = !"REFRESH".equals(action);
        if (!Set.of("CONFIRM","APPROVE","REJECT","RESUME","REFRESH").contains(action)
                || body.size() != 2 + (bound ? 1 : 0) + ("REJECT".equals(action) ? 1 : 0)
                || bound && !binding.isObject()) throw error("COPILOT_REQUEST_INVALID",400);
        if ("CONFIRM".equals(action)) {
            id(binding.path("taskId"));
            if (binding.size()!=2 || !binding.path("draftRevision").isInt() || binding.path("draftRevision").asInt() < 1)
                throw error("COPILOT_DRAFT_BINDING_INVALID",400);
        } else if (bound) {
            id(binding.path("proposalId"));
            if (binding.size()!=3 || !binding.path("proposalVersion").isInt() || binding.path("proposalVersion").asInt() < 1
                    || !binding.path("proposalContentHash").asText().matches("[a-f0-9]{64}"))
                throw error("COPILOT_PROPOSAL_BINDING_INVALID",400);
        }
        String reason = "REJECT".equals(action) ? boundedText(body.path("reason"),400) : null;
        return turn(id, messageId(body), "action", action, reason, bound ? binding : null);
    }

    private JsonNode turn(UUID id, UUID message, String kind, String value, String reason, JsonNode binding) {
        ReentrantLock lock = dispatchLocks[Math.floorMod(id.hashCode(), dispatchLocks.length)];
        if (!lock.tryLock()) throw error("COPILOT_TURN_IN_PROGRESS",503);
        try {
            return dispatchTurn(id, message, kind, value, reason, binding);
        } finally {
            lock.unlock();
        }
    }

    private JsonNode dispatchTurn(UUID id, UUID message, String kind, String value, String reason, JsonNode binding) {
        ObjectNode request = command("TURN", id).put("messageId", message.toString()).put(kind, value);
        if (reason != null) request.put("reason", reason);
        if (binding != null) request.set("binding", binding);
        JsonNode view = call(request);
        String action = view.path("action").asText("NONE");
        if ("NONE".equals(action)) return publicView(view);
        ObjectNode patch = MerchantLedger.JSON.createObjectNode();
        try {
            dispatch(action, view, operationKey(id, message), patch);
        } catch (CommonException failure) {
            if (failure.getCode() >= 500) throw failure;
            patch.removeAll().put("error", failure.getMessage()).put("assistantText", explain(failure.getMessage()));
        }
        ObjectNode update = command("UPDATE", id).put("messageId", message.toString());
        update.set("patch", patch);
        return publicView(call(update));
    }

    private void dispatch(String action, JsonNode view, UUID message, ObjectNode patch) {
        JsonNode params = view.path("params");
        if ("ANALYZE".equals(action)) {
            ObjectNode body = MerchantLedger.JSON.createObjectNode().put("question", params.path("goal").asText().replace('\n',' '));
            JsonNode shops = params.path("shopIds").isArray() ? params.path("shopIds") : view.path("shopIds");
            body.set("shopIds", shops);
            if (shops.size() >= 2 && java.util.stream.StreamSupport.stream(shops.spliterator(), false)
                    .allMatch(shop -> fixtureShops.contains(shop.asText())))
                body.put("marketingFixture", "NEXT53-SYNTHETIC-V1");
            taskPatch(tasks.submit(message, body), patch);
            return;
        }
        UUID task = id(view.path("taskId"));
        switch (action) {
            case "REFRESH":
                taskPatch(tasks.find(task), patch);
                return;
            case "DRAFT":
            case "REVISE":
                draft("REVISE".equals(action), task, view, params, patch);
                return;
            case "CONFIRM":
                JsonNode draft = view.path("draft");
                JsonNode plan = view.path("candidatePlan");
                if (draft.isMissingNode() || !plan.isObject()) throw error("COPILOT_DRAFT_UNAVAILABLE",422);
                patch.set("proposal", marketing.copilotConfirm(task, message, draft.path("shopId").asText(), plan,
                        CopilotCampaignTerms.terms(baseline(plan, draft.path("shopId").asText()),
                                draft.path("budgetCents").asLong(), draft.path("discountCents").asLong())));
                return;
            default:
                executeProposal(action, task, view, message, params, patch);
        }
    }

    private void draft(boolean revision, UUID task, JsonNode view, JsonNode params, ObjectNode patch) {
        if (view.path("proposal").isObject()) throw error("COPILOT_PROPOSAL_ALREADY_SUBMITTED",409);
        JsonNode previous = view.path("draft");
        String shop = revision ? previous.path("shopId").asText() : params.path("shopId").asText();
        requireShop(command("GET",null), shop);
        JsonNode plan = view.path("candidatePlan").isObject() ? view.path("candidatePlan") : marketing.copilotPreview(task);
        JsonNode candidate = candidate(plan, shop);
        JsonNode baseline = baseline(plan, shop);
        long budget = params.path("budgetCents").asLong(revision ? previous.path("budgetCents").asLong() : baseline.path("maxCostCents").asLong());
        long oldDiscount = revision ? previous.path("discountCents").asLong() : baseline.path("unitDiscountCents").asLong();
        long discount = params.path("discountCents").asLong(oldDiscount);
        int days = params.path("durationDays").asInt(1);
        if (days != 1) throw error("COPILOT_DURATION_UNSUPPORTED",422);
        ObjectNode terms = CopilotCampaignTerms.terms(baseline, budget, discount);
        long pay = candidate.at("/snapshot/marketingProposal/payValueCents").asLong();
        ObjectNode draft = terms.deepCopy().put("shopId", shop).put("durationDays", days)
                .put("revision", previous.path("revision").asInt()+1).put("payValueCents", pay)
                .put("faceValueCents", pay+discount).put("goal", params.path("goal").asText(previous.path("goal").asText(
                        view.path("report").path("question").asText("改善门店经营"))))
                .put("validation", "PASS").put("provenance", "REPLAY");
        draft.set("evidenceRefs", candidate.at("/snapshot/marketingProposal/evidenceRefs"));
        draft.set("riskCodes", candidate.at("/snapshot/marketingProposal/riskCodes"));
        if (revision) {
            draft.putObject("previousTerms").put("budgetCents",previous.path("budgetCents").asLong())
                    .put("discountCents",oldDiscount).put("costCents",previous.path("costCents").asLong());
        }
        patch.set("draft", draft);
        patch.set("candidatePlan", plan);
    }

    private void executeProposal(String action, UUID task, JsonNode view, UUID message, JsonNode params, ObjectNode patch) {
        JsonNode bound = view.path("proposal");
        UUID proposal = id(bound.path("proposalId"));
        JsonNode portfolio = marketing.view(task);
        JsonNode fresh = proposal(portfolio, proposal);
        if (!fresh.path("proposalContentHash").equals(bound.path("proposalContentHash"))
                || !fresh.path("version").equals(bound.path("version"))) throw error("COPILOT_PROPOSAL_CHANGED",409);
        if (!fresh.path("canDecide").asBoolean()) throw error("OWNER_REQUIRED",403);
        ObjectNode body = MerchantLedger.JSON.createObjectNode().put("version", fresh.path("version").asInt());
        switch (action) {
            case "APPROVE":
            case "REJECT":
                body.put("decision", action).put("acknowledged", true);
                if ("REJECT".equals(action)) body.put("reason", boundedText(params.path("reason"),400));
                JsonNode updated = proposal(marketing.decision(proposal, message, body, true), proposal);
                patch.set("proposal", updated);
                patch.set("approval", event(updated, "APPROVE".equals(action) ? "SIMULATED_APPROVED" : "SIMULATED_REJECTED"));
                break;
            case "RESUME":
                if (!marketing.isolatedPublicationEnabled()) throw error("MARKETING_NOT_FOUND",404);
                JsonNode currentDecision = event(fresh, "SIMULATED_APPROVED");
                if (!currentDecision.path("eventId").equals(view.path("approval").path("eventId")))
                    throw error("COPILOT_APPROVAL_CHANGED",409);
                if (!"SIMULATED_EXECUTION_RECORDED".equals(fresh.path("status").asText()))
                    fresh = proposal(marketing.simulate(proposal, message, body, true), proposal);
                patch.set("proposal", fresh);
                patch.set("campaign", marketing.publishCampaign(proposal, body, true));
                break;
            case "REVIEW":
                patch.set("review", marketing.campaignResults(proposal));
                break;
            default:
                throw error("COPILOT_ACTION_UNSUPPORTED",422);
        }
    }

    private static void taskPatch(MerchantLedger.Task task, ObjectNode patch) {
        patch.put("taskId", task.taskId.toString()).put("taskState", task.state);
        if (task.report != null && task.report.isObject()) patch.set("report", task.report);
        if (Set.of("UNKNOWN", "FAILED", "CANCELLED", "RESULT_VERIFICATION_REQUIRED").contains(task.state))
            patch.put("error", "COPILOT_ANALYSIS_UNVERIFIED").put("assistantText", "分析未取得可核验的结果，请查看任务状态。系统没有发起新的分析。");
    }

    private static JsonNode candidate(JsonNode plan, String shop) {
        for (JsonNode item : plan.path("proposals"))
            if (shop.equals(item.path("shopId").asText()) && "WAITING_APPROVAL".equals(item.path("status").asText()))
                return item;
        throw error("COPILOT_DRAFT_UNAVAILABLE",422);
    }

    private static ObjectNode baseline(JsonNode plan, String shop) {
        JsonNode row = candidate(plan, shop);
        MerchantProposalEligibilityGuard.beforeOwnerAction(row);
        return MerchantMarketingReplayRules.check(row, plan.path("budget"));
    }

    private static JsonNode proposal(JsonNode portfolio, UUID proposal) {
        for (JsonNode row : portfolio.path("proposals"))
            if (proposal.toString().equals(row.path("proposalId").asText())) return row;
        throw error("COPILOT_PROPOSAL_CHANGED",409);
    }

    private static JsonNode event(JsonNode proposal, String type) {
        for (JsonNode row : proposal.path("audit"))
            if (type.equals(row.path("eventType").asText()) && "OWNER".equals(row.path("actorRole").asText())) return row;
        throw error("COPILOT_APPROVAL_REQUIRED",409);
    }

    private JsonNode publicView(JsonNode value) {
        ObjectNode view = value.deepCopy();
        view.remove(java.util.List.of("action", "params", "candidatePlan"));
        refreshCards(view);
        if (value.path("archivedTasks").isArray()) {
            var history = view.putArray("archivedTasks");
            for (JsonNode item : value.path("archivedTasks")) {
                ObjectNode archived = item.deepCopy();
                try {
                    refreshCards(archived);
                    history.add(archived);
                } catch (CommonException failure) {
                    if (failure.getCode()!=404 && failure.getCode()!=403) throw failure;
                }
            }
        }
        return view;
    }

    private void refreshCards(ObjectNode view) {
        if (view.path("taskId").isTextual()) {
            MerchantLedger.Task task = tasks.find(id(view.path("taskId")));
            view.put("taskState", task.state);
            if (task.report != null && task.report.isObject()) view.set("report", task.report);
        }
        if (view.path("proposal").isObject()) {
            JsonNode fresh = proposal(marketing.view(id(view.path("taskId"))), id(view.path("proposal").path("proposalId")));
            view.set("proposal", fresh);
            view.put("isolatedPublicationAvailable", marketing.isolatedPublicationEnabled() && fresh.path("canDecide").asBoolean());
            if (!fresh.path("canDecide").asBoolean()) view.remove(java.util.List.of("approval", "campaign", "review"));
        }
    }

    private ObjectNode command(String op, UUID id) {
        Long actor = UserContext.getUser();
        if (actor == null || actor <= 0) throw error("MERCHANT_SESSION_REQUIRED",401);
        ObjectNode command = MerchantLedger.JSON.createObjectNode().put("op",op).put("actor",actor.toString());
        if (id != null) command.put("conversationId",id.toString());
        var allowed = command.putArray("allowed");
        for (var row : access.allowed(actor)) allowed.add(row.get("shopId"));
        return command;
    }

    private void requireShop(ObjectNode command, String shop) {
        for (JsonNode allowed : command.path("allowed"))
            if (shop.equals(allowed.asText())) {
                access.require(command.path("actor").asLong(),Long.parseLong(shop));
                return;
            }
        throw error("SHOP_NOT_ACCESSIBLE",404);
    }

    private JsonNode call(ObjectNode request) {
        try {
            byte[] payload = MerchantLedger.bytes(request);
            if (payload.length > WIRE_LIMIT) throw error("COPILOT_REQUEST_TOO_LARGE",422);
            HttpRequest httpRequest = HttpRequest.newBuilder(broker).timeout(Duration.ofSeconds(12))
                    .header("Content-Type","application/json").header("x-marketing-plan",token)
                    .POST(HttpRequest.BodyPublishers.ofByteArray(payload)).build();
            HttpResponse<java.io.InputStream> response = http.send(httpRequest,HttpResponse.BodyHandlers.ofInputStream());
            try (var stream = response.body()) {
                byte[] bytes = stream.readNBytes(WIRE_LIMIT+1);
                if (bytes.length > WIRE_LIMIT) throw error("COPILOT_RESPONSE_TOO_LARGE",503);
                JsonNode data = MerchantLedger.json(new String(bytes,StandardCharsets.UTF_8));
                if (response.statusCode() != 200) {
                    int status = response.statusCode();
                    String detail = data.path("detail").asText("COPILOT_REQUEST_FAILED");
                    throw error(detail.matches("[A-Z_]{4,80}") ? detail : "COPILOT_REQUEST_FAILED",status);
                }
                return data;
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw error("COPILOT_OUTCOME_UNKNOWN",503);
        } catch (IOException | IllegalArgumentException failure) {
            throw error("COPILOT_OUTCOME_UNKNOWN",503);
        }
    }

    private static UUID messageId(JsonNode body) {
        UUID id = id(body.path("messageId"));
        if (id.version()!=7 || id.variant()!=2) throw error("COPILOT_UUIDV7_REQUIRED",400);
        return id;
    }

    static UUID operationKey(UUID conversation, UUID message) {
        ByteBuffer bits = ByteBuffer.wrap(MerchantLedger.hash(
                (conversation + "/" + message).getBytes(StandardCharsets.UTF_8)));
        long timestamp = message.getMostSignificantBits() & 0xffffffffffff0000L;
        return new UUID(timestamp | 0x7000L | (bits.getLong() & 0xfffL),
                0x8000000000000000L | (bits.getLong() & 0x3fffffffffffffffL));
    }

    private static UUID id(JsonNode value) {
        if (!value.isTextual() || !value.asText().matches("[a-f0-9-]{36}")) throw error("COPILOT_ID_INVALID",400);
        try { return UUID.fromString(value.asText()); }
        catch (IllegalArgumentException failure) { throw error("COPILOT_ID_INVALID",400); }
    }

    private static String boundedText(JsonNode value, int max) {
        String text = value.isTextual() ? value.asText().strip() : "";
        if (text.isBlank() || text.length()>max || text.codePoints().anyMatch(c -> Character.isISOControl(c) && c!='\n'))
            throw error("COPILOT_TEXT_INVALID",400);
        return text;
    }

    private static String explain(String code) {
        switch (code) {
            case "COPILOT_BUDGET_INSUFFICIENT": return "当前预算不足以覆盖发放计划，请提高预算上限，或继续降低单张优惠。";
            case "COPILOT_VOUCHER_LIMIT": return "这次优惠超出本门店已校验的活动范围，请输入较小的单张优惠。";
            case "COPILOT_DURATION_UNSUPPORTED": return "当前支持一天的限量券活动，请把活动周期设为一天。";
            case "COPILOT_DRAFT_UNAVAILABLE": return "现有证据不足以生成该门店的可执行限量券方案。";
            case "COPILOT_PROPOSAL_ALREADY_SUBMITTED": return "正式提案已锁定。要改变方案，需要先结束当前提案并开启新的经营任务。";
            case "OWNER_REQUIRED":
            case "SHOP_NOT_ACCESSIBLE": return "当前门店权限不足，未继续执行。";
            default: return "本次操作未能通过业务校验，请核对当前方案。";
        }
    }

    private static CommonException error(String code, int status) { return new CommonException(code,status); }
}
