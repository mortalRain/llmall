package com.llmall.common.security.agent;

import com.llmall.common.constant.AuthConstants;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import java.time.Clock;
import java.util.*;

/** One current-state Redis round trip. No positive authorization cache. */
public final class AgentSessionValidator implements AgentSessionCheck {
    private static final DefaultRedisScript<Long> CHECK=new DefaultRedisScript<>(
        "if redis.call('exists', KEYS[1]) == 1 then return 0 end " +
        "local at=redis.call('get',KEYS[2]); if at then " +
        "if not string.match(at,'^%d+$') then return -1 end " +
        "if tonumber(at)>tonumber(ARGV[1]) then return 0 end end return 1",Long.class);
    private final StringRedisTemplate redis;
    private final Clock clock;
    public AgentSessionValidator(StringRedisTemplate redis,Clock clock){this.redis=Objects.requireNonNull(redis);this.clock=Objects.requireNonNull(clock);}
    public void requireCurrent(AgentOperatorContext c){
        if(c.getSessionExp()<=clock.instant().getEpochSecond())throw new AgentSecurityException(401,"AUTH_EXPIRED");
        Long result;
        try {result=redis.execute(CHECK,Arrays.asList(AuthConstants.REDIS_BLACKLIST+c.getSessionJti(),AuthConstants.REDIS_GLOBAL_LOGOUT_AT+c.getOperatorId()),Long.toString(c.getSessionIatMs()));}
        catch(RuntimeException e){throw AgentSecurityException.unavailable();}
        if(result==null||result<0)throw AgentSecurityException.unavailable();
        if(result!=1)throw AgentSecurityException.invalid();
    }
}
