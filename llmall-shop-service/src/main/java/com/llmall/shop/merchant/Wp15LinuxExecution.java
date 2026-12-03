package com.llmall.shop.merchant;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import org.springframework.core.env.MapPropertySource;
import org.springframework.core.env.StandardEnvironment;

/** Runs the frozen dispatch and Recovery entry points on the isolated Linux network. */
public final class Wp15LinuxExecution {
    public static void main(String[] args) throws Exception {
        if (args.length!=1 || !System.getProperty("os.name").equals("Linux"))
            throw new IllegalArgumentException("Linux fixture role required");
        var env=new StandardEnvironment();
        var values=new HashMap<String,Object>();
        var config=MerchantLedger.JSON.readTree(Files.readAllBytes(Path.of("/runtime/service.json")));
        config.fields().forEachRemaining(item -> values.put(item.getKey(),item.getValue().asText()));
        env.getPropertySources().addFirst(new MapPropertySource("wp15-isolated",values));
        if (!MerchantDomainRead.wp15Linux(env))
            throw new IllegalArgumentException("WP15 isolated profile required");
        var worker=new DockerMerchantWorker(System.getenv("WP15_WORKER_IMAGE"),System.getenv("WP15_WORKER_RUN"),
                Wp15EngineQueue::command,true);
        java.util.function.Consumer<String> probe=point -> {
            var entry=point.startsWith("{")
                ? (com.fasterxml.jackson.databind.node.ObjectNode)MerchantLedger.json(point)
                : MerchantLedger.JSON.createObjectNode().put("event",point);
            System.out.println(entry.put("role",args[0]));
        };
        if ("supervisor".equals(args[0])) {
            try (var supervisor=new MerchantSupervisor(env,() -> {
                throw new IllegalStateException("Only the isolated Docker Worker is authorized");
            },worker,probe)) {
                Files.writeString(Path.of("/tmp/wp15-ready"),args[0]);
                probe.accept("READY");
                while (!Thread.currentThread().isInterrupted()) {
                    if (supervisor.dispatchOne()) probe.accept("REPORT_STAGED");
                    Thread.sleep(250);
                }
            }
        } else if ("recovery".equals(args[0])) {
            try (var recovery=new MerchantRecovery(env,worker,probe)) {
                Files.writeString(Path.of("/tmp/wp15-ready"),args[0]);
                probe.accept("READY");
                while (!Thread.currentThread().isInterrupted()) {
                    if (recovery.publishOne()) probe.accept("REPORT_PUBLISHED");
                    Thread.sleep(300);
                }
            }
        } else {
            throw new IllegalArgumentException("Unknown Linux fixture role");
        }
    }
}
