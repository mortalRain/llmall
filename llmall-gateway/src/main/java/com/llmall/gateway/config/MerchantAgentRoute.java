package com.llmall.gateway.config;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.cloud.gateway.route.RouteLocator;
import org.springframework.cloud.gateway.route.builder.RouteLocatorBuilder;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration(proxyBeanMethods=false)
@ConditionalOnProperty(name="llmall.merchant-agent.api-enabled",havingValue="true")
public class MerchantAgentRoute {
    @Bean public RouteLocator merchantAgent(RouteLocatorBuilder builder,
            @Value("${llmall.merchant-agent.target:lb://shop-service}") String target) {
        return builder.routes().route("merchant-agent",r->r.path("/merchant-agent/**")
                .filters(f->f.removeRequestHeader("X-Merchant-Delegation").removeRequestHeader("X-Merchant-Permit")
                        .removeRequestHeader("X-Checkpoint-Permit").removeRequestHeader("X-Checkpoint-Verify"))
                .uri(target)).build();
    }
}
