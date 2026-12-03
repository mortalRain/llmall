package com.llmall.promotion.controller;

import com.llmall.api.agent.MerchantToolRequest;
import com.llmall.api.agent.MerchantToolRequest.Metric;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.format.annotation.DateTimeFormat;
import org.springframework.web.bind.annotation.*;
import com.llmall.common.exception.CommonException;
import javax.sql.DataSource;
import java.time.Clock;
import java.time.LocalDate;
import java.util.List;
import static org.springframework.http.HttpStatus.*;

@RestController
@ConditionalOnProperty(name="llmall.merchant-agent.tools-enabled",havingValue="true")
public class MerchantPromotionTool {
    private final JdbcTemplate jdbc;
    private final String secret;
    private final Clock clock=Clock.systemUTC();

    public MerchantPromotionTool(DataSource source,@Value("${llmall.merchant-agent.promotion-secret}") String secret) {
        this.secret=MerchantToolRequest.checkSecret(secret);
        jdbc=new JdbcTemplate(source);jdbc.setQueryTimeout(2);jdbc.setMaxRows(32);
    }

    @GetMapping("/internal/merchant-agent/promotion")
    public List<Metric> read(@RequestParam long user,@RequestParam long shop,
            @RequestParam @DateTimeFormat(iso=DateTimeFormat.ISO.DATE) LocalDate start,
            @RequestParam @DateTimeFormat(iso=DateTimeFormat.ISO.DATE) LocalDate end,
            @RequestHeader(value="X-Merchant-Delegation", required=false) String assertion) {
        MerchantToolRequest req;
        try {req=new MerchantToolRequest(user,shop,start,end,clock);}
        catch(IllegalArgumentException invalid){throw new CommonException("MERCHANT_WINDOW_INVALID",BAD_REQUEST.value());}
        if(!req.verified("promotion",secret,assertion,clock))throw new CommonException("MERCHANT_TOOL_DENIED",FORBIDDEN.value());
        try {
            var lo=start.atStartOfDay();var hi=end.atStartOfDay();
            long claims=count("SELECT COUNT(*) FROM user_voucher WHERE shop_id=? AND receive_time>=? AND receive_time<?",shop,lo,hi);
            long uses=count("SELECT COUNT(*) FROM user_voucher WHERE shop_id=? AND use_time>=? AND use_time<?",shop,lo,hi);
            long active=count("SELECT COUNT(*) FROM voucher WHERE shop_id=? AND status=1",shop);
            return List.of(metric("coupon_claimed",claims,"按 receive_time"),
                           metric("coupon_used",uses,"按 use_time，非同一领券批次"),
                           metric("active_coupon_types",active,"当前启用券种，非历史状态"));
        } catch(RuntimeException error) {throw new CommonException("PROMOTION_TOOL_UNAVAILABLE",SERVICE_UNAVAILABLE.value());}
    }
    private long count(String fixed,Object... params){return jdbc.queryForObject(fixed,Long.class,params);}
    private Metric metric(String name,long value,String note){return new Metric("llmall-promotion-service",name,"AVAILABLE",value,"COUNT",note);}
}
