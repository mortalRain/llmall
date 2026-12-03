package com.llmall.common.security.agent;

import cn.hutool.jwt.JWT;
import cn.hutool.jwt.signers.JWTSignerUtil;
import com.fasterxml.jackson.core.JsonParser;
import com.fasterxml.jackson.databind.*;
import java.security.PublicKey;
import java.security.interfaces.RSAPublicKey;
import java.time.Clock;
import java.util.*;

/** Strict D1 only. Signature operations use the existing Hutool/JCA implementation. */
public final class AgentDelegationVerifier {
    private static final ObjectMapper JSON=new ObjectMapper().enable(JsonParser.Feature.STRICT_DUPLICATE_DETECTION)
            .enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);
    private static final Set<String> CLAIMS=Set.of("iss","aud","sub","azp","shop_id","scope","session_jti","session_iat_ms","session_exp","iat","nbf","exp","jti");
    private final boolean f06;
    private final long maxSkewMillis;
    private final Map<String,PublicKey> keys;
    private final Clock clock;
    public AgentDelegationVerifier(Map<String,PublicKey> keys,Clock clock){
        this(keys,clock,false,10);
    }
    public AgentDelegationVerifier(Map<String,PublicKey> keys,Clock clock,boolean f06,long maxSkewMillis){
        if(maxSkewMillis<0||maxSkewMillis>50)throw new IllegalArgumentException("Invalid deadline clock bound");
        this.f06=f06;this.maxSkewMillis=maxSkewMillis;
        if(keys==null||keys.isEmpty())throw new IllegalArgumentException("Agent verification keys required");
        keys.forEach((kid,key)->{if(!kid.matches("[A-Za-z0-9_-]{1,64}")||!(key instanceof RSAPublicKey)||((RSAPublicKey)key).getModulus().bitLength()<2048)throw new IllegalArgumentException("Invalid Agent verification key");});
        this.keys=Map.copyOf(keys);this.clock=Objects.requireNonNull(clock);
    }
    public AgentOperatorContext verify(String token,String shopId,String scope){
        try{
            AgentProtocol.id(shopId);
            if(token==null||token.length()>8192||!token.matches("[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+"))throw AgentSecurityException.invalid();
            String[] parts=token.split("\\.");
            byte[] encodedHeader=Base64.getUrlDecoder().decode(parts[0]);
            if(encodedHeader.length>512)throw AgentSecurityException.invalid();
            JsonNode header=JSON.readTree(encodedHeader);
            exact(header,Set.of("alg","typ","kid"));
            if(!"RS256".equals(text(header,"alg"))||!(f06?AgentProtocol.F06_TYPE:AgentProtocol.TYPE).equals(text(header,"typ")))throw AgentSecurityException.invalid();
            PublicKey key=keys.get(text(header,"kid"));
            if(key==null||!JWT.of(token).setSigner(JWTSignerUtil.rs256(key)).verify())throw AgentSecurityException.invalid();
            JsonNode c=JSON.readTree(Base64.getUrlDecoder().decode(parts[1]));Set<String> expected=new HashSet<>(CLAIMS);
            if(f06){expected.add("budget_issued_at_ms");expected.add("deadline_at_ms");}
            exact(c,expected);
            AgentDeadline deadline=f06?AgentDeadline.receive(number(c,"budget_issued_at_ms"),number(c,"deadline_at_ms"),clock,System::nanoTime,maxSkewMillis):null;
            if(!AgentProtocol.ISSUER.equals(text(c,"iss"))||!AgentProtocol.AUDIENCE.equals(text(c,"aud"))||!AgentProtocol.CALLER.equals(text(c,"azp")))throw AgentSecurityException.invalid();
            String user=AgentProtocol.id(text(c,"sub")),shop=AgentProtocol.id(text(c,"shop_id"));
            if(!shop.equals(shopId))throw new AgentSecurityException(404,"SHOP_NOT_ACCESSIBLE");
            String session=safe(c,"session_jti"),jti=safe(c,"jti");
            long iat=number(c,"iat"),nbf=number(c,"nbf"),exp=number(c,"exp"),sessionExp=number(c,"session_exp"),sessionIat=number(c,"session_iat_ms"),now=clock.instant().getEpochSecond();
            if(nbf!=iat||exp<=iat||exp-iat>60||exp>sessionExp||sessionIat/1000>iat||iat>now+5||nbf>now+5||iat>now+60)throw AgentSecurityException.invalid();
            // session_exp is strict: clock skew never extends the underlying session.
            if(sessionExp<=now||exp<=now-5)throw new AgentSecurityException(401,"AUTH_EXPIRED");
            JsonNode a=c.get("scope");Set<String> scopes=new HashSet<>();
            if(!a.isArray()||a.size()<1||a.size()>5)throw AgentSecurityException.invalid();
            for(JsonNode v:a)if(!v.isTextual()||!AgentProtocol.SCOPES.contains(v.textValue())||!scopes.add(v.textValue()))throw AgentSecurityException.invalid();
            if(!scopes.contains(scope))throw new AgentSecurityException(403,"SCOPE_DENIED");
            AgentOperatorContext result=new AgentOperatorContext(user,shop,session,jti,scopes,sessionIat,sessionExp,exp);
            if(deadline!=null){if(deadline.getDeadlineAtMillis()>exp*1000L||deadline.getDeadlineAtMillis()>sessionExp*1000L)throw AgentSecurityException.invalid();deadline.check();result.withDeadline(deadline);}
            return result;
        }catch(AgentSecurityException e){throw e;}catch(Exception e){throw AgentSecurityException.invalid();}
    }
    private static void exact(JsonNode node,Set<String> expected){
        if(node==null||!node.isObject()||node.size()!=expected.size())throw AgentSecurityException.invalid();
        node.fieldNames().forEachRemaining(k->{if(!expected.contains(k))throw AgentSecurityException.invalid();});
    }
    private static String text(JsonNode c,String name){JsonNode v=c.get(name);if(v==null||!v.isTextual())throw AgentSecurityException.invalid();return v.textValue();}
    private static String safe(JsonNode c,String name){String s=text(c,name);if(!s.matches("[A-Za-z0-9._-]{1,128}"))throw AgentSecurityException.invalid();return s;}
    private static long number(JsonNode c,String name){JsonNode v=c.get(name);if(v==null||!v.isIntegralNumber()||!v.canConvertToLong()||v.longValue()<0||v.longValue()>9007199254740991L)throw AgentSecurityException.invalid();return v.longValue();}
}
