package com.llmall.shop.service;

import com.baomidou.mybatisplus.core.conditions.query.QueryWrapper;
import com.llmall.common.security.agent.*;
import com.llmall.shop.mapper.ShopMapper;
import com.llmall.shop.mapper.ShopStaffMapper;
import com.llmall.shop.domain.po.ShopStaff;
import com.llmall.shop.domain.enums.ShopStaffRole;
import org.springframework.transaction.annotation.*;
import java.util.List;

/** Reuses the authoritative shop/staff mappers; no isStaff shortcut or positive cache. */
public class AgentShopAuthorizationService implements AgentReadOnlyAccessPolicy.ShopAuthorizer {
    private final ShopMapper shops;
    private final ShopStaffMapper staff;
    public AgentShopAuthorizationService(ShopMapper shops,ShopStaffMapper staff){this.shops=shops;this.staff=staff;}
    @Override
    @Transactional(readOnly=true,propagation=Propagation.REQUIRES_NEW,isolation=Isolation.READ_COMMITTED,timeout=1)
    public String requireRole(AgentOperatorContext context){
        try{return requireBusinessRole(Long.parseLong(context.getOperatorId()),Long.parseLong(context.getShopId()));}
        catch(NumberFormatException failure){throw AgentSecurityException.unavailable();}
    }
    public String requireBusinessRole(long userId,long shopId){
        try{
            Long shop=shopId,user=userId;
            if(shops.selectById(shop)==null)throw new AgentSecurityException(404,"SHOP_NOT_ACCESSIBLE");
            List<ShopStaff> rows=staff.selectList(new QueryWrapper<ShopStaff>().eq("shop_id",shop).eq("user_id",user));
            if(rows==null||rows.size()!=1)throw new AgentSecurityException(404,"SHOP_NOT_ACCESSIBLE");
            ShopStaff row=rows.get(0);
            if(!shop.equals(row.getShopId())||!user.equals(row.getUserId()))throw new AgentSecurityException(404,"SHOP_NOT_ACCESSIBLE");
            ShopStaffRole role=ShopStaffRole.from(row.getRole());
            if(role==null||!role.canManageStaff())throw new AgentSecurityException(404,"SHOP_NOT_ACCESSIBLE");
            return role.name();
        }catch(AgentSecurityException e){throw e;}catch(RuntimeException failure){throw AgentSecurityException.unavailable();}
    }
}
