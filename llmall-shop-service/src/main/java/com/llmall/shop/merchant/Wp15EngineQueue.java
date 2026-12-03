package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/** Test-only mailbox interface to the run-owned Docker Desktop controller. */
public final class Wp15EngineQueue {
    private static final Path ROOT=Path.of("/engine");
    private Wp15EngineQueue() {}

    private static Path submit(List<String> commands) throws IOException {
        Path folder=ROOT.resolve(UUID.randomUUID().toString());
        Files.createDirectory(folder);
        Path staging=folder.resolve("request.tmp");
        Files.write(staging,MerchantLedger.bytes(commands),StandardOpenOption.CREATE_NEW);
        try {
            Files.move(staging,folder.resolve("request.json"),StandardCopyOption.ATOMIC_MOVE);
        } catch (AtomicMoveNotSupportedException unavailable) {
            Files.move(staging,folder.resolve("request.json"));
        }
        return folder;
    }

    static String command(int seconds,String... arguments) throws IOException,InterruptedException {
        Path folder=submit(List.of(arguments));
        Path response=folder.resolve("response.json");
        long due=System.nanoTime()+Duration.ofSeconds(seconds).toNanos();
        while (!Files.isRegularFile(response) && System.nanoTime()<due) Thread.sleep(25);
        if (!Files.isRegularFile(response) || Files.size(response)>32768)
            throw new IOException("Scoped engine command outcome unknown");
        JsonNode result=MerchantLedger.JSON.readTree(Files.readAllBytes(response));
        if (!result.path("ok").asBoolean(false)) throw new IOException("Scoped engine command denied or failed");
        return result.path("output").asText().strip();
    }

    static Process attach(String id) throws IOException {
        return new ProcessBuilder("java","-XX:ActiveProcessorCount=1","-Xms8m","-Xmx24m","-cp",
            System.getProperty("java.class.path"),Wp15EngineQueue.class.getName(),id).start();
    }

    private static Thread copyInput(Path folder) {
        Thread input=new Thread(() -> {
            try (OutputStream destination=Files.newOutputStream(folder.resolve("stdin"),StandardOpenOption.CREATE_NEW)) {
                byte[] bytes=new byte[8192];
                for (int n;(n=System.in.read(bytes))!=-1;) {
                    destination.write(bytes,0,n);
                    destination.flush();
                }
                Files.createFile(folder.resolve("stdin.eof"));
            } catch (IOException failure) {
                System.err.println("WP15_ATTACH_INPUT_FAILED");
            }
        },"worker-staged-input");
        input.setDaemon(true);
        input.start();
        return input;
    }

    public static void main(String[] args) throws Exception {
        if (args.length!=1 || !args[0].matches("[a-f0-9]{64}"))
            throw new IllegalArgumentException("Expected a verified Worker ID");
        Path folder=submit(List.of("start","--attach","--interactive",args[0]));
        copyInput(folder);
        Path stdout=folder.resolve("stdout");
        Path response=folder.resolve("response.json");
        long cursor=0;
        long due=System.nanoTime()+Duration.ofSeconds(25).toNanos();
        while (System.nanoTime()<due) {
            boolean finished=Files.isRegularFile(response);
            if (Files.isRegularFile(stdout)) {
                byte[] buffer=Files.readAllBytes(stdout);
                if (buffer.length>300000) throw new IOException("Worker output bound");
                if (buffer.length>cursor) {
                    System.out.write(buffer,(int)cursor,buffer.length-(int)cursor);
                    System.out.flush();
                    cursor=buffer.length;
                }
            }
            if (finished) {
                JsonNode result=MerchantLedger.JSON.readTree(Files.readAllBytes(response));
                if (!result.path("ok").asBoolean(false)) System.exit(2);
                return;
            }
            Thread.sleep(25);
        }
        throw new IOException("Scoped attach deadline");
    }
}
