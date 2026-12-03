package com.llmall.content.controller;

import com.llmall.api.agent.MerchantToolRequest;
import com.llmall.api.agent.MerchantToolRequest.Metric;
import com.llmall.content.domain.po.BlogComments;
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
public class MerchantContentTool {
    private static final String WHERE=" FROM blog_comments c JOIN blog b ON b.id=c.blog_id "
            + "WHERE b.shop_id=? AND b.status=1 AND c.status=? AND c.create_time>=? AND c.create_time<?";
    private final JdbcTemplate jdbc;
    private final String secret;
    private final Clock clock=Clock.systemUTC();

    public MerchantContentTool(DataSource source,@Value("${llmall.merchant-agent.content-secret}") String secret) {
        this.secret=MerchantToolRequest.checkSecret(secret);
        jdbc=new JdbcTemplate(source);jdbc.setQueryTimeout(2);jdbc.setMaxRows(32);
    }

    @GetMapping("/internal/merchant-agent/content")
    public List<Metric> read(@RequestParam long user,@RequestParam long shop,
            @RequestParam @DateTimeFormat(iso=DateTimeFormat.ISO.DATE) LocalDate start,
            @RequestParam @DateTimeFormat(iso=DateTimeFormat.ISO.DATE) LocalDate end,
            @RequestHeader(value="X-Merchant-Delegation", required=false) String assertion) {
        MerchantToolRequest req;
        try {req=new MerchantToolRequest(user,shop,start,end,clock);}
        catch(IllegalArgumentException invalid){throw new CommonException("MERCHANT_WINDOW_INVALID",BAD_REQUEST.value());}
        if(!req.verified("content",secret,assertion,clock))throw new CommonException("MERCHANT_TOOL_DENIED",FORBIDDEN.value());
        try {
            Object[] args={shop,BlogComments.STATUS_NORMAL,start.atStartOfDay(),end.atStartOfDay()};
            long count=jdbc.queryForObject("SELECT COUNT(*)"+WHERE,Long.class,args);
            // Project only fixed labels. Review text and identifiers never enter the analytics payload.
            var labels=jdbc.queryForList("SELECT CASE WHEN c.content LIKE '%排队%' THEN '等候' "
                    +"WHEN c.content LIKE '%服务%' THEN '服务' WHEN c.content LIKE '%价格%' THEN '价格' "
                    +"ELSE '其他反馈' END"+WHERE+" ORDER BY c.create_time DESC,c.id DESC LIMIT 10",String.class,args);
            return List.of(new Metric("llmall-content-service","review_count","AVAILABLE",count,"COUNT","已公开评论关联笔记所属门店"),
                           new Metric("llmall-content-service","review_samples",labels.isEmpty()?"UNAVAILABLE":"AVAILABLE",
                                   null,"TEXT",labels.isEmpty()?"无可用样本":String.join("、",labels)));
        } catch(RuntimeException error) {throw new CommonException("CONTENT_TOOL_UNAVAILABLE",SERVICE_UNAVAILABLE.value());}
    }
}
