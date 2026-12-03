package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.llmall.api.agent.MerchantToolRequest;
import com.llmall.common.utils.UserContext;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.*;
import com.llmall.common.exception.CommonException;

import java.sql.SQLException;
import java.time.LocalDate;
import java.util.*;
import java.util.stream.Collectors;

@RestController
@RequestMapping("/merchant-agent")
@ConditionalOnProperty(name="llmall.merchant-agent.api-enabled",havingValue="true")
public class MerchantApi {
    @org.springframework.beans.factory.annotation.Value("${llmall.merchant-agent.marketing-fixture-sha256:}")
    private String marketingDataset = "";
    @org.springframework.beans.factory.annotation.Value("${llmall.merchant-agent.marketing-fixture-start:}")
    private String marketingStart = "";
    @org.springframework.beans.factory.annotation.Value("${llmall.merchant-agent.marketing-fixture-end:}")
    private String marketingEnd = "";
    @org.springframework.beans.factory.annotation.Value("${llmall.merchant-agent.marketing-fixture-reference-end:}")
    private String marketingReferenceEnd = "";
    @org.springframework.beans.factory.annotation.Value("${llmall.merchant-agent.marketing-fixture-shops:101,202,303}")
    private String marketingShops = "101,202,303";
    @org.springframework.beans.factory.annotation.Value("${llmall.merchant-agent.worker-docker-next48:false}")
    private boolean marketingDockerConfigured;
    private final MerchantLedger ledger;
    private final MerchantAccess.Shops access;

    MerchantApi(MerchantLedger ledger,MerchantAccess.Shops access){this.ledger=ledger;this.access=access;}

    @GetMapping("/shops")
    public List<Map<String,String>> shops(){return access.allowed(user());}

    @GetMapping("/tasks")
    public List<MerchantLedger.Task> list(){long user=user();return sql(()->ledger.tasks(user,ids(user),null));}

    @GetMapping("/tasks/{task}")
    public MerchantLedger.Task find(@PathVariable UUID task){return find(user(),task);}

    @PostMapping("/tasks")
    @ResponseStatus(HttpStatus.ACCEPTED)
    public MerchantLedger.Task submit(@RequestHeader("Idempotency-Key") UUID key,@RequestBody JsonNode request) {
        long user=user();
        int shopCount=request.path("shopIds").size();
        if(key.version()!=7||key.variant()!=2||!request.isObject()||request.size()!=1+(request.has("question")?1:0)+(request.has("marketingFixture")?1:0)||!request.path("shopIds").isArray()
                ||shopCount<1||shopCount>3)throw bad("ONE_TO_THREE_SHOPS_AND_UUIDV7_REQUIRED");
        String question=null;
        if(request.has("question")){
            JsonNode value=request.get("question");
            if(!value.isTextual())throw bad("MERCHANT_QUESTION_INVALID");
            question=value.textValue().strip();
            if(question.isBlank()||question.length()>400||question.codePoints().anyMatch(Character::isISOControl))
                throw bad("MERCHANT_QUESTION_INVALID");
        }
        final String boundQuestion=question;
        LocalDate today=LocalDate.now(MerchantToolRequest.ZONE);
        String fixtureHash=null;
        if(request.has("marketingFixture")){
            if(!"NEXT53-SYNTHETIC-V1".equals(request.path("marketingFixture").asText())
                    ||!marketingDockerConfigured||!marketingDataset.matches("[a-f0-9]{64}")||shopCount<2||question==null)
                throw bad("MARKETING_FIXTURE_UNAVAILABLE");
            fixtureHash=marketingDataset;
        }
        final String boundFixture=fixtureHash;
        final LocalDate end=boundFixture==null ? today : fixtureReferenceEnd(today);
        List<Long> shops=new ArrayList<>();
        request.path("shopIds").forEach(shop->{
            if(!shop.isTextual()||!shop.textValue().matches("[1-9][0-9]{0,18}"))throw bad("INVALID_SHOP");
            try{shops.add(Long.parseLong(shop.textValue()));}catch(NumberFormatException invalid){throw bad("INVALID_SHOP");}
        });
        if(new HashSet<>(shops).size()!=shopCount)throw bad("DISTINCT_SHOPS_REQUIRED");
        List<Long> allowed=ids(user);
        if(!allowed.containsAll(shops))throw new CommonException("SHOP_NOT_ACCESSIBLE",HttpStatus.NOT_FOUND.value());
        shops.forEach(shop->access.require(user,shop));
        if(boundFixture!=null){
            if(!fixtureShops().containsAll(shops))throw bad("MARKETING_FIXTURE_SCOPE_UNAVAILABLE");
            if(!fixtureContains(end)){
                UUID existing=sql(()->ledger.replayMarketing(user,key,shops,boundQuestion,boundFixture));
                if(existing==null)throw bad("MARKETING_FIXTURE_SCOPE_UNAVAILABLE");
                return find(user,existing);
            }
        }
        UUID task=sql(()->ledger.admit(user,key,shops,allowed,end,boundQuestion,boundFixture));
        return find(user,task);
    }

    @PostMapping("/tasks/{task}/cancel")
    public Map<String,String> cancel(@PathVariable UUID task) {
        long user=user();
        find(user,task);
        return Map.of("state",sql(()->ledger.cancel(user,task)));
    }

    private LocalDate fixtureReferenceEnd(LocalDate today) {
        if (marketingReferenceEnd.isEmpty()) return today;
        try {
            return LocalDate.parse(marketingReferenceEnd);
        } catch (java.time.DateTimeException invalid) {
            throw bad("MARKETING_FIXTURE_SCOPE_UNAVAILABLE");
        }
    }

    private Set<Long> fixtureShops() {
        try {
            String[] values=marketingShops.split(",",-1);
            if(values.length<2||values.length>3)throw bad("MARKETING_FIXTURE_SCOPE_UNAVAILABLE");
            Set<Long> ids=new HashSet<>();
            for(String value:values) {
                if(!value.matches("[1-9][0-9]{0,18}")||!ids.add(Long.parseLong(value)))
                    throw bad("MARKETING_FIXTURE_SCOPE_UNAVAILABLE");
            }
            return ids;
        } catch(NumberFormatException invalid) {
            throw bad("MARKETING_FIXTURE_SCOPE_UNAVAILABLE");
        }
    }

    private boolean fixtureContains(LocalDate end){
        try{return !end.minusDays(14).isBefore(LocalDate.parse(marketingStart))
                    && !end.isAfter(LocalDate.parse(marketingEnd));}
        catch(java.time.DateTimeException invalid){return false;}
    }

    private MerchantLedger.Task find(long user,UUID task) {
        return sql(()->ledger.tasks(user,ids(user),task)).stream().findFirst()
                .orElseThrow(()->new CommonException("PERSONAL_TASK_NOT_FOUND",HttpStatus.NOT_FOUND.value()));
    }
    private List<Long> ids(long user) {
        return access.allowed(user).stream().map(x->Long.parseLong(x.get("shopId"))).collect(Collectors.toList());
    }
    private static long user(){
        Long id=UserContext.getUser();
        if(id==null||id<=0)throw new CommonException("MERCHANT_SESSION_REQUIRED",HttpStatus.UNAUTHORIZED.value());
        return id;
    }
    private static CommonException bad(String message){return new CommonException(message,HttpStatus.BAD_REQUEST.value());}
    @FunctionalInterface private interface Sql<T>{T read()throws SQLException;}
    private static <T> T sql(Sql<T> operation){
        try{return operation.read();}
        catch(SQLException e){
            String state=e.getSQLState();
            if("23505".equals(state))throw new CommonException("IDEMPOTENCY_CONFLICT",HttpStatus.CONFLICT.value());
            if("23514".equals(state)||"22023".equals(state))throw bad("MERCHANT_REQUEST_INVALID");
            if("02000".equals(state))throw new CommonException("PERSONAL_TASK_NOT_FOUND",HttpStatus.NOT_FOUND.value());
            throw new CommonException("MERCHANT_LEDGER_UNAVAILABLE",HttpStatus.SERVICE_UNAVAILABLE.value());
        }
    }
}
