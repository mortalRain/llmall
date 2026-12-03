package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariDataSource;
import org.slf4j.LoggerFactory;
import org.springframework.core.env.Environment;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.sql.*;
import java.time.*;
import java.util.*;

final class MerchantLedger implements AutoCloseable {
    static final ObjectMapper JSON=new ObjectMapper();
    private final HikariDataSource api,issuer,reader;

    MerchantLedger(Environment env) {
        List<String> keys=List.of("personal-password","scope-password","reader-password");
        if(env.containsProperty("llmall.merchant-agent.supervisor-password")
            ||env.containsProperty("llmall.merchant-agent.recovery-password")
            ||keys.stream().map(key->env.getRequiredProperty("llmall.merchant-agent."+key)).distinct().count()!=3)
            throw new IllegalArgumentException("merchant API credential isolation");
        api=MerchantJdbc.pool(env,"ops_personal_api_runtime","personal-password",false);
        HikariDataSource scope=null;
        try {
            scope=MerchantJdbc.pool(env,"ops_scope_issuer","scope-password",false);
            reader=MerchantJdbc.pool(env,"ops_tenant_reader","reader-password",true);
            issuer=scope;
        } catch(RuntimeException error) {
            if(scope!=null)scope.close();api.close();throw error;
        }
    }

    UUID admit(long id,UUID key,List<Long> shops,List<Long> authority,LocalDate end,String question) throws SQLException {
        return admit(id,key,shops,authority,end,question,null);
    }

    UUID admit(long id,UUID key,List<Long> shops,List<Long> authority,LocalDate end,String question,String fixtureHash) throws SQLException {
        Map<String,Object> inputBinding=Map.of("stock","READ_ONLY","start",end.minusDays(7).toString(),"end",end.toString(),
                "shops",shops.stream().map(Objects::toString).toArray(String[]::new));
        if(question!=null){
            inputBinding=new TreeMap<>(inputBinding);
            inputBinding.put("question",question);
        }
        if(fixtureHash!=null)inputBinding.put("marketingFixtureHash",fixtureHash);
        byte[] request=requestBytes(shops,question,fixtureHash);
        byte[] input=bytes(inputBinding);
        byte[] grant=bytes(List.of(id,authority));
        String sql="SELECT ops.admit_personal_task(?,?,?,?,?::ops.sha256,?,?::ops.sha256,?::ops.sha256,?::jsonb,?,?)";
        try(Connection c=api.getConnection();PreparedStatement q=c.prepareStatement(sql)) {
            q.setLong(1,id);q.setObject(2,UUID.randomUUID());q.setObject(3,UUID.randomUUID());q.setObject(4,key);
            q.setBytes(5,hash(request));q.setBytes(6,request);q.setBytes(7,hash(grant));q.setBytes(8,hash(input));
            q.setString(9,new String(input,StandardCharsets.UTF_8));
            Array a=array(c,shops);
            try{
                q.setArray(10,a);q.setObject(11,OffsetDateTime.now(ZoneOffset.UTC).plusMinutes(2));
                try(ResultSet r=q.executeQuery()) {if(!r.next())throw new SQLException("missing task id");return r.getObject(1,UUID.class);}
            } finally {a.free();}
        }
    }

    UUID replayMarketing(long user,UUID key,List<Long> shops,String question,String fixtureHash) throws SQLException {
        try(Connection conn=api.getConnection(); PreparedStatement query=conn.prepareStatement(
                "SELECT ops.replay_personal_marketing_task(?,?,?)")) {
            query.setLong(1,user);
            query.setObject(2,key);
            query.setBytes(3,requestBytes(shops,question,fixtureHash));
            try(ResultSet rows=query.executeQuery()){
                return rows.next()?rows.getObject(1,UUID.class):null;
            }
        }
    }

    private static byte[] requestBytes(List<Long> shops,String question,String fixtureHash) {
        if(question==null && fixtureHash==null)
            return bytes(Map.of("kind","MERCHANT_PREVIOUS_SEVEN_DAYS_V1","shops",shops));
        Map<String,Object> binding=new TreeMap<>(Map.of("kind","MERCHANT_PREVIOUS_SEVEN_DAYS_V2","shops",shops,"question",question));
        if(fixtureHash!=null)binding.put("marketingFixtureHash",fixtureHash);
        return bytes(binding);
    }

    List<Task> tasks(long id,List<Long> shops,UUID byId) throws SQLException {
        if(shops.isEmpty())return List.of();
        UUID scope=UUID.randomUUID();
        try {
            try(Connection c=issuer.getConnection();PreparedStatement p=c.prepareStatement(
                "SELECT ops.grant_personal_scope(?,?,?,clock_timestamp()+interval '20 seconds')")) {
                p.setObject(1,scope);p.setLong(2,id);
                Array a=array(c,shops);try{p.setArray(3,a);p.execute();}finally{a.free();}
            }
            try(Connection c=reader.getConnection();PreparedStatement p=c.prepareStatement(
                "SELECT task_id,created_at,display_state,report FROM ops.read_personal_tasks(?,?,NULL,NULL,?)")) {
                p.setObject(1,scope);p.setObject(2,byId);p.setInt(3,byId==null?20:1);
                try(ResultSet r=p.executeQuery()){
                    List<Task> result=new ArrayList<>();
                    while(r.next()) result.add(new Task(r.getObject(1,UUID.class),r.getObject(2,OffsetDateTime.class).toString(),
                            r.getString(3),byId==null||r.getString(4)==null?null:json(r.getString(4))));
                    return result;
                }
            }
        } finally {
            try(Connection c=issuer.getConnection();PreparedStatement p=c.prepareStatement("SELECT ops.revoke_read_scope(?)")) {
                p.setObject(1,scope);p.execute();
            } catch(SQLException error){LoggerFactory.getLogger(MerchantLedger.class).warn("MERCHANT_SCOPE_REVOCATION_FAILED");}
        }
    }

    String cancel(long id,UUID task) throws SQLException {
        try(Connection c=api.getConnection();PreparedStatement p=c.prepareStatement("SELECT ops.cancel_personal_task(?,?)")){
            p.setLong(1,id);p.setObject(2,task);
            try(ResultSet r=p.executeQuery()){if(!r.next())throw new SQLException("missing cancellation state");return r.getString(1);}
        }
    }

    Connection marketingConnection() throws SQLException { return api.getConnection(); }

    private static Array array(Connection c,List<Long> shops)throws SQLException {
        return c.createArrayOf("numeric",shops.stream().map(BigDecimal::valueOf).toArray(BigDecimal[]::new));
    }
    static byte[] bytes(Object result) {
        try{return JSON.writeValueAsBytes(result);}catch(java.io.IOException error){throw new IllegalArgumentException("invalid report");}
    }
    static JsonNode json(String raw) {
        try{return JSON.readTree(raw);}catch(java.io.IOException error){throw new IllegalArgumentException("invalid JSON");}
    }
    static byte[] hash(byte[] value) {
        try{return MessageDigest.getInstance("SHA-256").digest(value);}
        catch(java.security.GeneralSecurityException error){throw new IllegalStateException(error);}
    }
    static String hex(byte[] value) {
        StringBuilder builder=new StringBuilder(value.length*2);
        for(byte b:value)builder.append(String.format(Locale.ROOT,"%02x",Byte.toUnsignedInt(b)));
        return builder.toString();
    }
    @Override public void close(){reader.close();issuer.close();api.close();}

    static final class Task {
        public final UUID taskId;
        public final String createdAt,state;
        public final JsonNode report;
        Task(UUID taskId,String createdAt,String state,JsonNode report){this.taskId=taskId;this.createdAt=createdAt;this.state=state;this.report=report;}
    }
}
