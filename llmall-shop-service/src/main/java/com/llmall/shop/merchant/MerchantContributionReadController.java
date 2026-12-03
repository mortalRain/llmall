package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.llmall.common.exception.CommonException;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Profile;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import javax.servlet.http.HttpServletResponse;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

@RestController
@RequestMapping("/merchant-agent/tasks/{task}/reviews/{shop}/contribution")
@Profile("(wp13-isolated | wp15-isolated) & !prod & !production")
@ConditionalOnProperty(name={"llmall.merchant-agent.api-enabled","llmall.merchant-agent.marketing-enabled",
        "llmall.merchant-agent.contribution-synthetic-enabled"},havingValue="true")
final class MerchantContributionReadController {
    private static final String CACHE="private, no-store";
    private static final Set<String> QUERY=Set.of("historical","reportHash","checkpointId","reviewVersion","ledgerHash");
    private final MerchantContributionReadService service;

    MerchantContributionReadController(MerchantContributionReadService service) {
        this.service=service;
    }

    @GetMapping
    JsonNode read(@PathVariable UUID task,@PathVariable long shop,@RequestParam Map<String,String> consistency,
                  HttpServletResponse response) {
        response.setHeader("Cache-Control",CACHE);
        if (!QUERY.containsAll(consistency.keySet()) || !Set.of("false","true").contains(consistency.getOrDefault("historical","false")))
            throw new CommonException("CONTRIBUTION_QUERY_INVALID",400);
        return service.read(task,shop,"true".equals(consistency.get("historical")),consistency);
    }

    @RequestMapping(method={RequestMethod.POST,RequestMethod.PUT,RequestMethod.PATCH,RequestMethod.DELETE})
    ResponseEntity<Void> rejectWrite() {
        return ResponseEntity.status(405).header("Allow","GET").header("Cache-Control",CACHE).build();
    }
}
