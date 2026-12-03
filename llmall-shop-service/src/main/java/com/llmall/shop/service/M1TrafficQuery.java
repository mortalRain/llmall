package com.llmall.shop.service;

import com.llmall.api.agent.M1ReadContract;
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

/** Offline component only: deliberately has no Spring bean registration. */
public final class M1TrafficQuery {
    private final JdbcTemplate jdbc;
    private final TransactionTemplate tx;
    private final Clock clock;
    public M1TrafficQuery(DataSource source,Clock clock){
        this.clock=Objects.requireNonNull(clock);jdbc=new JdbcTemplate(source);jdbc.setQueryTimeout(1);jdbc.setMaxRows(32);
        tx=new TransactionTemplate(new DataSourceTransactionManager(source));tx.setReadOnly(true);tx.setTimeout(1);tx.setIsolationLevel(TransactionDefinition.ISOLATION_REPEATABLE_READ);
    }
    public Map<String,Object> read(Window w){
        try{return tx.execute(status->build(w));}catch(AgentSecurityException failure){throw failure;}catch(RuntimeException failure){throw new AgentSecurityException(503,"SOURCE_UNAVAILABLE");}
    }
    private Map<String,Object> build(Window w){
        Map<LocalDate,long[]> rows=new HashMap<>();
        jdbc.query("SELECT stat_date,pv,uv FROM shop_stat WHERE shop_id=? AND stat_date>=? AND stat_date<? ORDER BY stat_date",rs->{
            LocalDate d=rs.getDate(1).toLocalDate();if(rows.put(d,new long[]{number(rs.getObject(2)),number(rs.getObject(3))})!=null)throw badData();
        },Long.parseLong(w.shopId),java.sql.Date.valueOf(w.from),java.sql.Date.valueOf(w.to));
        List<Object> days=new ArrayList<>();List<String> missing=new ArrayList<>();long total=0;int observed=0;
        for(LocalDate d:w.dates()){
            long[] values=rows.get(d);Map<String,Object> metrics=new LinkedHashMap<>();
            if(values==null){missing.add(d.toString());metrics.put("pv",unavailable("MISSING","COUNT","No retained shop_stat row","traffic.pv"));metrics.put("dailyUvEstimate",unavailable("MISSING","COUNT","No retained shop_stat row","traffic.daily_uv"));}
            else {observed++;total=add(total,values[0]);metrics.put("pv",available(values[0],"COUNT","EXACT_RECORDS","traffic.pv"));metrics.put("dailyUvEstimate",available(values[1],"COUNT","ESTIMATED","traffic.daily_uv"));}
            days.add(Map.of("date",d.toString(),"metrics",metrics));
        }
        Map<String,Object> data=new LinkedHashMap<>();data.put("days",days);
        data.put("pvObservedSubtotal",observed==0?unavailable("MISSING","COUNT","No retained shop_stat rows","traffic.pv"):metric(total,"COUNT","EXACT_RECORDS",missing.isEmpty()?"UNKNOWN":"PARTIAL","AVAILABLE",null,"traffic.pv"));
        data.put("periodUniqueUv",unavailable("UNSUPPORTED","COUNT","Daily HLL estimates cannot be summed into period unique visitors","traffic.period_uv"));
        return response(w,clock,"llmall-shop-service",missing,List.of("Retained shop_stat history only; collection coverage UNKNOWN; missing dates are not zero.","UV is a daily HyperLogLog estimate (nominal standard error 0.81%); no period deduplication.","No realtime Redis read or ingestion watermark; cross-service snapshots are not atomic."),data);
    }
}
