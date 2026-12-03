package com.llmall.trade.controller;

import com.llmall.api.agent.MerchantToolRequest;
import com.llmall.api.agent.MerchantToolRequest.Metric;
import com.llmall.trade.service.M1OrderMetricsQuery;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.format.annotation.DateTimeFormat;
import org.springframework.web.bind.annotation.*;
import com.llmall.common.exception.CommonException;
import javax.sql.DataSource;
import java.time.Clock;
import java.time.LocalDate;
import java.util.Map;
import java.util.List;
import static org.springframework.http.HttpStatus.*;

@RestController
@ConditionalOnProperty(name="llmall.merchant-agent.tools-enabled",havingValue="true")
public class MerchantTradeTool {
    private final Clock clock=Clock.systemUTC();
    private final String secret;
    private final M1OrderMetricsQuery orders;

    public MerchantTradeTool(DataSource source,@Value("${llmall.merchant-agent.trade-secret}") String secret) {
        this.secret=MerchantToolRequest.checkSecret(secret);
        orders=new M1OrderMetricsQuery(source,clock);
    }

    @GetMapping("/internal/merchant-agent/trade")
    public List<Metric> read(@RequestParam long user,@RequestParam long shop,
            @RequestParam @DateTimeFormat(iso=DateTimeFormat.ISO.DATE) LocalDate start,
            @RequestParam @DateTimeFormat(iso=DateTimeFormat.ISO.DATE) LocalDate end,
            @RequestHeader(value="X-Merchant-Delegation", required=false) String assertion) {
        MerchantToolRequest req;
        try {req=new MerchantToolRequest(user,shop,start,end,clock);}
        catch(IllegalArgumentException invalid){throw new CommonException("MERCHANT_WINDOW_INVALID",BAD_REQUEST.value());}
        if(!req.verified("trade",secret,assertion,clock))throw new CommonException("MERCHANT_TOOL_DENIED",FORBIDDEN.value());
        try {
            Map<?,?> data=(Map<?,?>)orders.read(req.window(clock,false)).get("data");
            Map<?,?> summary=(Map<?,?>)data.get("summary");
            return List.of(metric(summary,"createdCount","orders_created","COUNT","按订单创建日"),
                    metric(summary,"tradePaymentConfirmedCount","trade_paid_orders","COUNT","按交易确认支付时间，不等同支付网关成功"),
                    metric(summary,"tradePaymentConfirmedAmountCents","trade_confirmed_cents","CNY_FEN","total_fee 应收分，非净收入"),
                    metric(summary,"verifiedVoucherCount","verified_vouchers","COUNT","券订单按核销时间"),
                    new Metric("llmall-trade-service","exact_paid_orders","UNAVAILABLE",null,"COUNT","缺少门店级支付网关事件"));
        } catch(RuntimeException error) {throw new CommonException("TRADE_TOOL_UNAVAILABLE",SERVICE_UNAVAILABLE.value());}
    }

    private Metric metric(Map<?,?> summary,String field,String metric,String unit,String note) {
        Map<?,?> source=(Map<?,?>)summary.get(field);
        return new Metric("llmall-trade-service",metric,"AVAILABLE",((Number)source.get("value")).longValue(),unit,note);
    }
}
