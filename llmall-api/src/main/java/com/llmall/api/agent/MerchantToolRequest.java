package com.llmall.api.agent;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Clock;
import java.time.LocalDate;
import java.time.ZoneId;
import java.time.temporal.ChronoUnit;
import java.util.Base64;
import java.util.List;
import java.util.Map;

/** Exact read-only Java-to-domain delegation. Keys are scoped per audience. */
public final class MerchantToolRequest {
    public static final ZoneId ZONE = ZoneId.of("Asia/Shanghai");
    public final long user, shop;
    public final LocalDate start, end;

    public MerchantToolRequest(long user,long shop,LocalDate start,LocalDate end,Clock clock) {
        if (user <= 0 || shop <= 0 || start == null || end == null
                || ChronoUnit.DAYS.between(start,end)!=7
                || end.isAfter(LocalDate.now(clock.withZone(ZONE)))
                || start.isBefore(LocalDate.now(clock.withZone(ZONE)).minusDays(31))) {
            throw new IllegalArgumentException("MERCHANT_WINDOW_INVALID");
        }
        this.user=user;
        this.shop=shop;
        this.start=start;
        this.end=end;
    }

    public M1ReadContract.Window window(Clock clock,boolean orders) {
        return new M1ReadContract.Window(Long.toString(shop),
                Map.of("from",List.of(start.toString()),"to",List.of(end.toString())),clock,orders);
    }

    public String sign(String audience,String secret,Clock clock) {
        long issued=clock.instant().getEpochSecond();
        return issued+"."+mac(audience,secret,issued);
    }

    public boolean verified(String audience,String secret,String assertion,Clock clock) {
        if (assertion==null || !assertion.matches("[0-9]{1,12}\\.[A-Za-z0-9_-]{43}")) return false;
        int separator=assertion.indexOf('.');
        long issued=Long.parseLong(assertion.substring(0,separator));
        long now=clock.instant().getEpochSecond();
        if (issued>now+1||issued<now-15) return false;
        return MessageDigest.isEqual(assertion.substring(separator+1).getBytes(StandardCharsets.US_ASCII),
                mac(audience,secret,issued).getBytes(StandardCharsets.US_ASCII));
    }

    public static String checkSecret(String secret) {
        if (secret==null || secret.length()<32) throw new IllegalArgumentException("Missing private merchant tool credential");
        return secret;
    }

    private String mac(String audience,String secret,long issued) {
        try {
            Mac mac=Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(checkSecret(secret).getBytes(StandardCharsets.UTF_8),"HmacSHA256"));
            return Base64.getUrlEncoder().withoutPadding().encodeToString(mac.doFinal(
                    ("merchant-read-v1:"+audience+":"+user+":"+shop+":"+start+":"+end+":"+issued)
                            .getBytes(StandardCharsets.US_ASCII)));
        } catch (java.security.GeneralSecurityException unavailable) {
            throw new IllegalStateException("MERCHANT_AUTH_UNAVAILABLE");
        }
    }

    public static final class Metric {
        public final String source,metric,status,unit,note;
        public final Long value;
        public Metric(String source,String metric,String status,Long value,String unit,String note) {
            this.source=source; this.metric=metric; this.status=status; this.value=value; this.unit=unit; this.note=note;
        }
    }

    public static final class ShopMetrics {
        public final String shopName;
        public final List<Metric> metrics;
        public ShopMetrics(String shopName,List<Metric> metrics) {this.shopName=shopName;this.metrics=List.copyOf(metrics);}
    }
}
