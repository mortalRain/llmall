package com.llmall.shop.merchant;

import com.llmall.api.agent.MerchantToolRequest;
import com.llmall.api.agent.MerchantToolRequest.Metric;
import com.llmall.api.agent.MerchantToolRequest.ShopMetrics;
import com.llmall.shop.mapper.ShopMapper;
import com.llmall.shop.mapper.ShopStaffMapper;
import com.llmall.shop.service.AgentShopAuthorizationService;
import com.llmall.shop.service.M1TrafficQuery;
import com.llmall.common.security.agent.AgentSecurityException;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.format.annotation.DateTimeFormat;
import org.springframework.web.bind.annotation.*;
import com.llmall.common.exception.CommonException;
import javax.sql.DataSource;
import java.time.Clock;
import java.time.LocalDate;
import java.util.*;
import static org.springframework.http.HttpStatus.*;

@RestController
@ConditionalOnProperty(name="llmall.merchant-agent.tools-enabled",havingValue="true")
public class MerchantShopTool {
    private final String secret;
    private final M1TrafficQuery traffic;
    private final AgentShopAuthorizationService authorization;
    private final ShopMapper shops;
    private final Clock clock=Clock.systemUTC();

    public MerchantShopTool(DataSource source,ShopMapper shops,ShopStaffMapper staff,
                           @Value("${llmall.merchant-agent.shop-secret}") String secret){
        this.secret=MerchantToolRequest.checkSecret(secret);
        this.traffic=new M1TrafficQuery(source,clock);this.shops=shops;
        this.authorization=new AgentShopAuthorizationService(shops,staff);
    }

    @GetMapping("/internal/merchant-agent/shop")
    public ShopMetrics read(@RequestParam long user,@RequestParam long shop,
          @RequestParam @DateTimeFormat(iso=DateTimeFormat.ISO.DATE) LocalDate start,
          @RequestParam @DateTimeFormat(iso=DateTimeFormat.ISO.DATE) LocalDate end,
          @RequestHeader(value="X-Merchant-Delegation", required=false) String assertion){
        MerchantToolRequest req;
        try{req=new MerchantToolRequest(user,shop,start,end,clock);}
        catch(IllegalArgumentException invalid){throw new CommonException("MERCHANT_WINDOW_INVALID",BAD_REQUEST.value());}
        if(!req.verified("shop",secret,assertion,clock))throw new CommonException("MERCHANT_TOOL_DENIED",FORBIDDEN.value());
        String name;
        try {
            authorization.requireBusinessRole(user,shop);
            var selected=shops.selectById(shop);
            if(selected==null)throw new CommonException("SHOP_NOT_ACCESSIBLE",NOT_FOUND.value());
            name=selected.getName();
        } catch(AgentSecurityException invalid){throw new CommonException(invalid.getCode(),invalid.getStatus());}
        List<Metric> rows=new ArrayList<>();
        try {
            Map<?,?> data=(Map<?,?>)traffic.read(req.window(clock,false)).get("data");
            Map<?,?> pv=(Map<?,?>)data.get("pvObservedSubtotal");
            long uv=0;
            int available=0;
            int length=0;
            for(Object raw:(List<?>)data.get("days")){
                Map<?,?> day=(Map<?,?>)raw;
                Map<?,?> daily=(Map<?,?>)day.get("metrics");
                Map<?,?> metric=(Map<?,?>)daily.get("dailyUvEstimate");
                Map<?,?> observed=(Map<?,?>)daily.get("pv");
                String dayId=Objects.toString(day.get("date"));
                rows.add(value("pv_"+dayId,number(observed.get("value")),observed.get("value")==null?"UNAVAILABLE":"AVAILABLE","留存日报"));
                rows.add(value("uv_"+dayId,number(metric.get("value")),metric.get("value")==null?"UNAVAILABLE":"AVAILABLE","日 HLL 估算"));
                if(metric.get("value")!=null) {uv=Math.addExact(uv,Objects.requireNonNull(number(metric.get("value"))));available++;}
                length++;
            }
            rows.add(value("pv_7d",number(pv.get("value")),pv.get("value")==null?"UNAVAILABLE":available<length?"PARTIAL":"AVAILABLE",
                    "已留存自然日报总计，缺行不是零"));
            rows.add(value("uv_daily_sum",available==0?null:uv,available==0?"UNAVAILABLE":available<length?"PARTIAL":"AVAILABLE",
                    "每日 HLL 估算之和，不代表七天去重"));
            rows.add(value("uv_period",null,"UNAVAILABLE","没有七天跨日去重口径"));
        } catch(RuntimeException failure) {
            rows=List.of(value("pv_7d",null,"UNAVAILABLE","流量源不可用"),
                         value("uv_daily_sum",null,"UNAVAILABLE","流量源不可用"),
                         value("uv_period",null,"UNAVAILABLE","没有七天跨日去重口径"));
        }
        return new ShopMetrics(name,rows);
    }

    private static Long number(Object value){return value==null?null:Long.parseLong(value.toString());}
    private static Metric value(String name,Long value,String status,String note){
        return new Metric("llmall-shop-service",name,status,value,"COUNT",note);
    }
}
