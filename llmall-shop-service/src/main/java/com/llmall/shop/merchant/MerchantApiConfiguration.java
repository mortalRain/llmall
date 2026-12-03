package com.llmall.shop.merchant;

import com.llmall.shop.mapper.ShopMapper;
import com.llmall.shop.mapper.ShopStaffMapper;
import com.llmall.shop.service.AgentShopAuthorizationService;
import com.llmall.shop.service.IShopStaffService;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.env.Environment;

@Configuration(proxyBeanMethods=false)
@ConditionalOnProperty(name="llmall.merchant-agent.api-enabled",havingValue="true")
class MerchantApiConfiguration {
    @Bean(destroyMethod="close") MerchantLedger merchantLedger(Environment env){return new MerchantLedger(env);}
    @Bean MerchantAccess.Shops merchantAccess(IShopStaffService staff,ShopMapper shops,ShopStaffMapper staffMapper){
        return MerchantAccess.service(staff,shops,new AgentShopAuthorizationService(shops,staffMapper));
    }
}
