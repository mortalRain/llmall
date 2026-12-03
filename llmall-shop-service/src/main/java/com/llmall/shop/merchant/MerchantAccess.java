package com.llmall.shop.merchant;

import com.llmall.shop.mapper.ShopMapper;
import com.llmall.shop.service.AgentShopAuthorizationService;
import com.llmall.shop.service.IShopStaffService;
import com.llmall.shop.domain.enums.ShopStaffRole;
import com.llmall.shop.domain.po.Shop;
import com.llmall.common.security.agent.AgentSecurityException;
import org.springframework.http.HttpStatus;
import com.llmall.common.exception.CommonException;
import java.util.*;
import java.util.stream.Collectors;

final class MerchantAccess {
    interface Shops {
        List<Map<String,String>> allowed(long user);
        Shop require(long user,long shop);
        default String role(long user,long shop){ return "MANAGER"; }
    }

    static Shops service(IShopStaffService staff,ShopMapper shops,AgentShopAuthorizationService authorization) {
        return new Shops(){
            public List<Map<String,String>> allowed(long user) {
                List<Long> ids=staff.queryMyStaff(user).stream().filter(item->{
                    ShopStaffRole role=ShopStaffRole.from(item.getRole());
                    return role!=null&&role.canManageStaff();
                }).map(item->item.getShopId()).distinct().sorted().limit(513).collect(Collectors.toList());
                if(ids.size()>512)throw new CommonException("MERCHANT_SCOPE_TOO_LARGE",HttpStatus.SERVICE_UNAVAILABLE.value());
                if(ids.isEmpty())return List.of();
                return shops.selectBatchIds(ids).stream().sorted(Comparator.comparing(Shop::getId))
                        .map(shop->Map.of("shopId",Long.toString(shop.getId()),"name",shop.getName())).collect(Collectors.toList());
            }
            public String role(long user,long shop){
                try{return authorization.requireBusinessRole(user,shop);}
                catch(AgentSecurityException failure){
                    throw new CommonException(failure.getCode(),failure.getStatus());
                }
            }
            public Shop require(long user,long shop){
                role(user,shop);
                Shop detail=shops.selectById(shop);
                if(detail==null)throw new CommonException("SHOP_NOT_ACCESSIBLE",HttpStatus.NOT_FOUND.value());
                return detail;
            }
        };
    }
    private MerchantAccess(){}
}
