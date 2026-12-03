package com.llmall.gateway.filters;

import java.util.regex.Pattern;
import org.springframework.core.Ordered;
import org.springframework.http.HttpHeaders;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ServerWebExchange;
import org.springframework.web.server.WebFilter;
import org.springframework.web.server.WebFilterChain;
import reactor.core.publisher.Mono;

@Component
public final class ContributionCacheBoundaryFilter implements WebFilter, Ordered {
    private static final Pattern CONTRIBUTION=Pattern.compile("/merchant-agent/tasks/[^/]+/reviews/[^/]+/contribution/?");

    @Override
    public Mono<Void> filter(ServerWebExchange exchange,WebFilterChain chain) {
        if (CONTRIBUTION.matcher(exchange.getRequest().getPath().pathWithinApplication().value()).matches())
            exchange.getResponse().beforeCommit(() -> {
                exchange.getResponse().getHeaders().set(HttpHeaders.CACHE_CONTROL,"private, no-store");
                return Mono.empty();
            });
        return chain.filter(exchange);
    }

    @Override
    public int getOrder() { return Ordered.HIGHEST_PRECEDENCE; }
}
