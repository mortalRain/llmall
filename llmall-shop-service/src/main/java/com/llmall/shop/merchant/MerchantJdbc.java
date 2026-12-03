package com.llmall.shop.merchant;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import org.springframework.core.env.Environment;
import java.sql.*;

final class MerchantJdbc {
    private MerchantJdbc() {}
    static HikariDataSource pool(Environment env,String role,String credential,boolean readOnly) {
        String url=env.getRequiredProperty("llmall.merchant-agent.postgres-url");
        boolean fixture=MerchantDomainRead.wp15Linux(env)
                && "jdbc:postgresql://postgres-ops:5432/next52_fixture".equals(url);
        if(!fixture && (!url.matches("jdbc:postgresql://[A-Za-z0-9.-]+:[0-9]{1,5}/[A-Za-z0-9_]+(?:\\?sslmode=verify-full)?")
                || !url.startsWith("jdbc:postgresql://127.0.0.1:")&&!url.endsWith("?sslmode=verify-full")))
            throw new IllegalArgumentException("Invalid merchant Postgres endpoint");
        HikariConfig c=new HikariConfig();
        c.setJdbcUrl(url);
        c.setUsername(role);
        c.setPassword(env.getRequiredProperty("llmall.merchant-agent."+credential));
        c.setPoolName("merchant-"+role);
        c.setReadOnly(readOnly);
        c.setMaximumPoolSize(3);
        c.setMinimumIdle(0);
        c.setConnectionTimeout(900);
        c.setValidationTimeout(500);
        c.addDataSourceProperty("ApplicationName","merchant-"+role);
        c.addDataSourceProperty("currentSchema","pg_catalog");
        c.addDataSourceProperty("connectTimeout",2);
        c.addDataSourceProperty("socketTimeout",5);
        c.addDataSourceProperty("readOnlyMode","always");
        c.addDataSourceProperty("options","-c statement_timeout=4000 -c lock_timeout=2000");
        HikariDataSource ds=new HikariDataSource(c);
        try(Connection conn=ds.getConnection(); Statement q=conn.createStatement();
            ResultSet r=q.executeQuery("SELECT session_user,current_user,current_setting('transaction_read_only')")){
            if(!r.next()||!role.equals(r.getString(1))||!role.equals(r.getString(2))
                    || !(readOnly?"on":"off").equals(r.getString(3)))
                throw new IllegalStateException("Merchant pool identity mismatch");
            return ds;
        } catch(SQLException | RuntimeException error) {
            ds.close();throw new IllegalStateException("Merchant pool unavailable");
        }
    }
}
