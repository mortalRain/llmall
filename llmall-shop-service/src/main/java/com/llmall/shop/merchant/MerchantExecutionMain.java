package com.llmall.shop.merchant;

import org.springframework.core.env.StandardEnvironment;
import java.util.List;

/** Launched separately from the Shop API; choose one operation role per JVM. */
public final class MerchantExecutionMain {
    private MerchantExecutionMain() {}
    public static void main(String[] args)throws Exception {
        StandardEnvironment env=new StandardEnvironment();
        if(args.length!=1||!List.of("supervisor","recovery").contains(args[0])
                ||!env.getProperty("llmall.merchant-agent.execution-enabled",Boolean.class,false))
            throw new IllegalArgumentException("Merchant execution is disabled");
        if(args[0].equals("supervisor")){
            try(MerchantSupervisor runner=new MerchantSupervisor(env)){
                while(!Thread.currentThread().isInterrupted()){
                    runner.dispatchOne();
                    Thread.sleep(750);
                }
            }
        } else {
            try(MerchantRecovery runner=new MerchantRecovery(env)){
                while(!Thread.currentThread().isInterrupted()){
                    runner.publishOne();
                    Thread.sleep(750);
                }
            }
        }
    }
}
