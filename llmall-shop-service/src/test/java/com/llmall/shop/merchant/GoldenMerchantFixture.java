package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.llmall.common.utils.UserContext;
import com.llmall.shop.domain.po.Shop;
import org.springframework.core.env.Environment;
import org.springframework.mock.env.MockEnvironment;
import org.springframework.web.server.ResponseStatusException;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.stream.Collectors;
import static org.junit.jupiter.api.Assertions.*;

/** Test-only merchant identity and staff authority injected into the real controller and ledger. */
final class GoldenMerchantFixture implements AutoCloseable {
    private static final List<String> SHOPS=List.of("101","202","303");
    private final MerchantLedger ledger;
    private final MerchantApi api;
    private final JsonNode source;
    private boolean revoked;

    GoldenMerchantFixture(Environment sourceEnv, JsonNode source) {
        this.source=source;
        String prefix="llmall.merchant-agent.";
        MockEnvironment settings=new MockEnvironment();
        settings.setProperty(prefix+"postgres-url",sourceEnv.getRequiredProperty(prefix+"postgres-url"));
        settings.setProperty(prefix+"personal-password",System.getenv("AG51_API"));
        settings.setProperty(prefix+"scope-password",System.getenv("AG51_SCOPE"));
        settings.setProperty(prefix+"reader-password",System.getenv("AG51_READER"));
        ledger=new MerchantLedger(settings);
        api=new MerchantApi(ledger,new MerchantAccess.Shops() {
            public List<Map<String,String>> allowed(long user) {
                List<String> ids=user==18 ? (revoked?SHOPS.subList(0,2):SHOPS) :
                        user==19 ? List.of("909","919","929") : List.of();
                return ids.stream().map(id->Map.of("shopId",id,"name","Synthetic "+id)).collect(Collectors.toList());
            }
            public Shop require(long user,long shop) {
                assertTrue(allowed(user).stream().anyMatch(row->row.get("shopId").equals(Long.toString(shop))));
                return new Shop();
            }
        });
    }

    UUID submit() {
        UserContext.setUser(18L);
        try {
            var request=MerchantLedger.JSON.createObjectNode().put("question",source.path("question").asText());
            request.putArray("shopIds").add("101").add("202").add("909");
            UUID key=UUID.fromString(source.path("idempotencyKey").asText());
            assertEquals(404,assertThrows(ResponseStatusException.class,()->api.submit(key,request)).getStatus().value());
            request.putArray("shopIds").add("101").add("202").add("303");
            assertNull(api.list().stream().filter(task->task.report!=null).findAny().orElse(null));
            var task=api.submit(key,request);
            assertNull(task.report);
            System.out.println("AG51_TASK "+task.taskId);
            return task.taskId;
        } finally { UserContext.removeUser(); }
    }

    void verifyAccessAndExport(UUID task) throws Exception {
        try {
            UserContext.setUser(18L);
            var result=api.find(task);
            assertEquals("SUCCEEDED",result.state);
            assertNotNull(result.report);
            Files.write(Path.of(System.getenv("AG51_REPORT")),MerchantLedger.bytes(result.report));
            UserContext.setUser(19L);
            assertEquals(404,assertThrows(ResponseStatusException.class,()->api.find(task)).getStatus().value());
            UserContext.setUser(18L);
            revoked=true;
            assertEquals(404,assertThrows(ResponseStatusException.class,()->api.find(task)).getStatus().value());
        } finally { UserContext.removeUser(); }
        System.out.println("AG51_AUTHORIZED_READ_AND_DENIALS_VERIFIED");
    }

    public void close(){ledger.close();}
}
