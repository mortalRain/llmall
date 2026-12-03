package com.llmall.trade.service;

import com.llmall.api.agent.M1ReadContract.Window;
import com.llmall.common.security.agent.AgentSecurityException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionTemplate;
import javax.sql.DataSource;
import java.time.*;
import java.util.*;
import static com.llmall.api.agent.M1ReadContract.*;

/** Isolated read query, not a Spring bean; no order state mutation or payment-domain access. */
public final class M1OrderMetricsQuery {
    private final JdbcTemplate jdbc;private final TransactionTemplate tx;private final Clock clock;
    public M1OrderMetricsQuery(DataSource source,Clock clock){
        this.clock=Objects.requireNonNull(clock);jdbc=new JdbcTemplate(source);jdbc.setQueryTimeout(1);jdbc.setMaxRows(32);
        tx=new TransactionTemplate(new DataSourceTransactionManager(source));tx.setReadOnly(true);tx.setTimeout(1);tx.setIsolationLevel(TransactionDefinition.ISOLATION_REPEATABLE_READ);
    }
    public Map<String,Object> read(Window w){try{return tx.execute(status->build(w));}catch(AgentSecurityException failure){throw failure;}catch(RuntimeException failure){throw new AgentSecurityException(503,"SOURCE_UNAVAILABLE");}}
    private void aggregate(Window w,String field,String extra,Map<LocalDate,long[]> buckets,int slot,boolean amount){
        // field/extra originate only from the three fixed invocations below, never request text.
        String sql="SELECT CAST("+field+" AS DATE),COUNT(*)"+(amount?",SUM(CAST(total_fee AS DECIMAL(38,0))),SUM(CASE WHEN total_fee IS NULL OR total_fee<0 THEN 1 ELSE 0 END)":"")+" FROM `order` WHERE shop_id=? AND "+field+">=? AND "+field+"<? "+extra+" GROUP BY CAST("+field+" AS DATE)";
        jdbc.query(sql,rs->{long[] values=buckets.get(rs.getDate(1).toLocalDate());if(values==null)throw badData();values[slot]=number(rs.getObject(2));if(amount){if(number(rs.getObject(4))!=0)throw badData();values[2]=number(rs.getObject(3));}},Long.parseLong(w.shopId),java.sql.Timestamp.valueOf(w.from.atStartOfDay()),java.sql.Timestamp.valueOf(w.to.atStartOfDay()));
    }
    private Map<String,Object> build(Window w){
        Map<LocalDate,long[]> buckets=new LinkedHashMap<>();for(LocalDate d:w.dates())buckets.put(d,new long[4]);
        aggregate(w,"create_time","",buckets,0,false);aggregate(w,"pay_time","",buckets,1,true);aggregate(w,"verify_time","AND order_type=2",buckets,3,false);
        long[] total=new long[4];List<Object> days=new ArrayList<>();for(Map.Entry<LocalDate,long[]> entry:buckets.entrySet()){for(int i=0;i<4;i++)total[i]=add(total[i],entry.getValue()[i]);days.add(Map.of("date",entry.getKey().toString(),"metrics",metrics(entry.getValue())));}
        return response(w,clock,"llmall-trade-service",Collections.emptyList(),List.of("Current retained order records by shop_id snapshot; historical coverage UNKNOWN.","Payment confirmation uses trade pay_time, not payment success time; amount is total_fee due, not net income.","create_time, pay_time and voucher verify_time are independently grouped; current status is not a payment-history filter.","Exact payments, unpaid cancellation and refunds unsupported; no cross-service atomic snapshot.","Asia/Shanghai LocalDateTime interpretation requires deployment JVM/JDBC/database timezone validation."),Map.of("orderType","ALL","summary",metrics(total),"days",days));
    }
    private Map<String,Object> metrics(long[] v){
        Map<String,Object> m=new LinkedHashMap<>();m.put("createdCount",available(v[0],"COUNT","EXACT_RECORDS","orders.created_count"));m.put("tradePaymentConfirmedCount",available(v[1],"COUNT","EXACT_RECORDS","orders.trade_payment_confirmed_count"));m.put("tradePaymentConfirmedAmountCents",available(v[2],"CNY_FEN","EXACT_RECORDS","orders.trade_payment_confirmed_amount_cents"));m.put("verifiedVoucherCount",available(v[3],"COUNT","EXACT_RECORDS","orders.verified_voucher_count"));
        Map<String,String> unsupported=Map.of("exactPaymentSucceededCount","payments.succeeded_count","exactPaidAmountCents","payments.succeeded_amount_cents","cancelledUnpaidCount","orders.cancelled_unpaid_count","refundCompletedCount","refunds.completed_count","refundAmountCents","refunds.amount_cents");
        for(String name:List.of("exactPaymentSucceededCount","exactPaidAmountCents","cancelledUnpaidCount","refundCompletedCount","refundAmountCents"))m.put(name,unavailable("UNSUPPORTED",name.endsWith("Cents")?"CNY_FEN":"COUNT","Authoritative event source and coverage not available in this read slice",unsupported.get(name)));return m;
    }
}
