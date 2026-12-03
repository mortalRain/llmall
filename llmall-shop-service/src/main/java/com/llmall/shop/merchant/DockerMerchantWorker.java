package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.core.env.Environment;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;

/** Host-side controller for this synthetic candidate. The Worker never receives the Engine endpoint. */
final class DockerMerchantWorker {
    private static final Path CLI = Path.of("D:/Docker/resources/bin/docker.exe");
    private static final String CLI_SHA = "6c699720bb9523dedb9eb5d22a49951ea9210dbdb1314a3554029eee9be76896";
    private static final String ENGINE = "64e12014-ba14-475a-b69c-35812e2579a1";
    private static final String ENDPOINT = "npipe:////./pipe/dockerDesktopLinuxEngine";
    private static final String PREFIX = "llmall.merchant-agent.";
    private static final String CONTAINER_PREFIX = "llmall-agent-";
    private static final String TMPFS = "rw,noexec,nosuid,nodev,size=64m,mode=1777";
    private final String image;
    private final String run;
    private final String stage;
    private final CommandRunner runner;
    private final boolean wp15Linux;
    private static final String WP15_LOG_LIMIT="2m";
    private static final String PROFILE = "next50-linux-amd64:uid=65532:gid=65532:net=none:ipc=private:"
            + "root=ro:cap=none:nnp:seccomp=default:restart=no:cpu=1:mem=512m:swap=512m:pids=64:"
            + "mounts=none:tmpfs=" + TMPFS + ":stdio-limit=300000";

    @FunctionalInterface
    interface CommandRunner { String run(int seconds, String... args) throws Exception; }

    UUID engineId() { return UUID.fromString(ENGINE); }
    String fixtureRun() { return run; }
    String imageId() { return image; }
    byte[] profileHash() {
        String profile=wp15Linux ? "wp15-synthetic-stdio:"+PROFILE+":json-file:2m:1" : PROFILE;
        return MerchantLedger.hash(profile.getBytes(StandardCharsets.US_ASCII));
    }

    DockerMerchantWorker(String image, String run, CommandRunner runner) {
        this(image,run,runner,false);
    }

    DockerMerchantWorker(String image,String run,CommandRunner runner,boolean wp15Linux) {
        if (!image.matches("sha256:[0-9a-f]{64}") || !run.matches("next50-[0-9]{8}-[0-9a-f]{8}"))
            throw new IllegalArgumentException("Noncanonical synthetic Worker identity");
        this.image = image;
        this.run = run;
        this.stage = "next50";
        this.runner = runner;
        this.wp15Linux=wp15Linux;
    }

    static DockerMerchantWorker configured(Environment env) {
        if (!env.getProperty(PREFIX + "worker-docker-next48", Boolean.class, false)) return null;
        if (env.getProperty(PREFIX + "model-live-enabled", Boolean.class, false))
            throw new IllegalArgumentException("Docker Worker requires MOCK_ONLY");
        return new DockerMerchantWorker(env.getRequiredProperty(PREFIX + "worker-image-id"),
                env.getRequiredProperty(PREFIX + "worker-fixture-run"), DockerMerchantWorker::nativeCommand);
    }

    String create(UUID generation) throws Exception {
        requireEngine();
        String name = name(generation);
        var arguments = new ArrayList<>(List.of("create", "--name", name, "--platform", "linux/amd64",
                "--label", "project=llmall-agent", "--label", "stage=" + stage,
                "--label", "environment=synthetic", "--label", "run-id=" + run,
                "--label", "generation=" + generation, "--network", "none", "--ipc", "private",
                "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--memory", "512m", "--memory-swap", "512m", "--cpus", "1",
                "--pids-limit", "64", "--user", "65532:65532", "--restart", "no",
                "--ulimit", "core=0:0", "--tmpfs", "/tmp:" + TMPFS,
                "--log-driver", wp15Linux?"json-file":"none"));
        if (wp15Linux) arguments.addAll(List.of("--log-opt","max-size="+WP15_LOG_LIMIT,"--log-opt","max-file=1"));
        arguments.addAll(List.of("--interactive",image));
        String id=containerId(command(12,arguments.toArray(new String[0])));
        if (!"created".equals(verified(id, generation).path("Status").asText()))
            throw new IOException("Docker Worker creation not proven");
        return id;
    }

    Process start(String id, UUID generation) throws Exception {
        if (!"created".equals(verified(id, generation).path("Status").asText()))
            throw new IOException("Docker Worker is not fresh");
        if (wp15Linux) return Wp15EngineQueue.attach(containerId(id));
        return builder("start", "--attach", "--interactive", containerId(id)).start();
    }

    boolean exitedSuccessfully(String id, UUID generation) throws Exception {
        JsonNode state = verified(id, generation);
        return cleanExit(state);
    }

    private static boolean cleanExit(JsonNode state) {
        return "exited".equals(state.path("Status").asText()) && !state.path("Running").asBoolean(true)
                && !state.path("OOMKilled").asBoolean(true) && state.path("ExitCode").asInt(-1) == 0
                && state.path("Error").asText("unknown").isEmpty();
    }

    boolean stopIfOwned(String id, UUID generation) throws Exception {
        if (id == null) return false;
        JsonNode state = verified(id, generation);
        if (state.path("Running").asBoolean()) {
            command(6, "stop", "--timeout", "2", id);
            state = verified(id, generation);
        }
        return "exited".equals(state.path("Status").asText()) && !state.path("Running").asBoolean(true);
    }

    void removePublished(String id, UUID generation) throws Exception {
        if (!exitedSuccessfully(id, generation)) throw new IOException("Successful Docker exit unproven");
        command(4, "rm", id);
    }

    static final class IdentityConflict extends IOException {
        IdentityConflict(String message) { super(message); }
    }

    String recover(UUID generation, String id, boolean published, java.util.function.Consumer<String> checkpoint) throws Exception {
        requireEngine();
        Set<String> candidates = new java.util.HashSet<>();
        candidates.addAll(list("--filter", "name=^/" + name(generation) + "$"));
        candidates.addAll(list("--filter", "label=run-id=" + run, "--filter", "label=generation=" + generation));
        if (id != null) candidates.addAll(list("--filter", "id=" + containerId(id)));
        if (candidates.isEmpty()) {
            requireEngine();
            return id == null ? "ABSENCE_UNPROVEN" : "ABSENT_VERIFIED";
        }
        if (candidates.size() != 1) throw new IdentityConflict("Duplicate Docker candidates");
        String found = candidates.iterator().next();
        if (id != null && !id.equals(found)) throw new IdentityConflict("Docker incarnation changed");
        JsonNode state = verified(found, generation);
        if (id == null) {
            if (!"created".equals(state.path("Status").asText())) throw new IdentityConflict("Unknown CREATE appears started");
            checkpoint.accept("R4");
            return found;
        }
        if (published && !cleanExit(state)) throw new IdentityConflict("Published container lacks a successful terminal state");
        if (state.path("Running").asBoolean()) {
            command(6, "stop", "--timeout", "2", id);
            state = verified(id, generation);
        }
        if (!Set.of("exited", "created").contains(state.path("Status").asText()) || state.path("Running").asBoolean(true))
            throw new IdentityConflict("Container is not safe for non-force removal");
        // Docker rejects non-force removal if a concurrent Start has won. If removal wins, the immutable ID can no longer start.
        boolean neverStarted = "created".equals(state.path("Status").asText())
                && zeroDockerTime(state.path("StartedAt")) && zeroDockerTime(state.path("FinishedAt"));
        command(4, "rm", id);
        checkpoint.accept("C12");
        return neverStarted ? "REMOVED_UNSTARTED" : "REMOVED";
    }

    private static boolean zeroDockerTime(JsonNode value) {
        return "0001-01-01T00:00:00Z".equals(value.asText());
    }

    private Set<String> list(String... filters) throws Exception {
        List<String> args = new ArrayList<>(List.of("ps", "--all", "--quiet", "--no-trunc"));
        args.addAll(List.of(filters));
        Set<String> ids = new java.util.HashSet<>();
        for (String line : command(4, args.toArray(new String[0])).split("\\R")) {
            if (!line.isEmpty()) ids.add(containerId(line));
        }
        return ids;
    }

    private JsonNode verified(String id, UUID generation) throws Exception {
        requireEngine();
        String projection = "[{{json .Id}},{{json .Name}},{{json .Image}},{{json .Config.Labels}},"
                + "{{json .Config.User}},{{json .HostConfig}},{{json .Mounts}},{{json .State}},"
                + "{{json .Config.Entrypoint}},{{json .Config.Env}},{{json .Config.Cmd}}]";
        JsonNode facts = MerchantLedger.JSON.readTree(command(4, "container", "inspect", "--format", projection, containerId(id)));
        JsonNode labels = facts.get(3), host = facts.get(5);
        JsonNode sec = host.path("SecurityOpt"), drop = host.path("CapDrop");
        JsonNode args = facts.get(8), env = facts.get(9);
        var log=host.path("LogConfig");
        boolean logMatches=wp15Linux
            ? "json-file".equals(log.path("Type").asText())
                && WP15_LOG_LIMIT.equals(log.at("/Config/max-size").asText()) && "1".equals(log.at("/Config/max-file").asText())
            : "none".equals(log.path("Type").asText());
        if (!id.equals(facts.get(0).asText()) || !("/" + name(generation)).equals(facts.get(1).asText())
                || !image.equals(facts.get(2).asText()) || !"65532:65532".equals(facts.get(4).asText())
                || !"llmall-agent".equals(labels.path("project").asText()) || !stage.equals(labels.path("stage").asText())
                || !"synthetic".equals(labels.path("environment").asText()) || !run.equals(labels.path("run-id").asText())
                || !generation.toString().equals(labels.path("generation").asText())
                || !"none".equals(host.path("NetworkMode").asText()) || host.path("Privileged").asBoolean(true)
                || !"private".equals(host.path("IpcMode").asText()) || !host.path("PidMode").asText().isEmpty()
                || !host.path("ReadonlyRootfs").asBoolean(false) || !host.path("CapAdd").isEmpty()
                || !host.path("Binds").isEmpty() || !host.path("Devices").isEmpty() || !host.path("DeviceRequests").isEmpty()
                || !host.path("PortBindings").isEmpty() || !facts.get(6).isEmpty() || !facts.get(10).isEmpty()
                || host.path("Tmpfs").size() != 1 || !TMPFS.equals(host.path("Tmpfs").path("/tmp").asText())
                || host.path("PidsLimit").asInt() != 64 || host.path("Memory").asLong() != 536870912L
                || host.path("MemorySwap").asLong() != 536870912L || host.path("NanoCpus").asLong() != 1_000_000_000L
                || !"no".equals(host.path("RestartPolicy").path("Name").asText())
                || !logMatches || sec.size() != 1
                || !List.of("no-new-privileges", "no-new-privileges:true").contains(sec.get(0).asText())
                || drop.size() != 1 || !"ALL".equals(drop.get(0).asText()) || args.size() != 6
                || !"/opt/venv/bin/python".equals(args.get(0).asText()) || !"-I".equals(args.get(1).asText())
                || !"-B".equals(args.get(2).asText()) || !"-u".equals(args.get(3).asText())
                || !"-m".equals(args.get(4).asText()) ||
                    !(wp15Linux?"merchant_slice.wp15_container_worker":"merchant_slice.container_worker").equals(args.get(5).asText())
                || !approvedEnvironment(env))
            throw new IdentityConflict("Docker Worker identity or isolation mismatch");
        return facts.get(7);
    }

    private static boolean approvedEnvironment(JsonNode env) {
        if (!env.isArray()) return false;
        boolean mock = false;
        for (JsonNode item : env) {
            String value = item.asText();
            if (value.equals("MERCHANT_MODEL_MODE=mock")) mock = true;
            else if (!value.matches("(?:PATH|LANG|GPG_KEY|PYTHON_VERSION|PYTHON_SHA256)=.*")
                    && !value.equals("LANGSMITH_TRACING=false") && !value.equals("LANGCHAIN_TRACING_V2=false")) return false;
        }
        return mock;
    }

    String name(UUID generation) {
        return CONTAINER_PREFIX + run + "-" + generation;
    }

    private void requireEngine() throws Exception {
        String data = command(3, "info", "--format", "{{.ID}}|{{.OSType}}|{{.Architecture}}");
        if (!(ENGINE + "|linux|x86_64").equals(data)) throw new IdentityConflict("Docker Desktop Engine identity mismatch");
    }

    private static String containerId(String value) throws IOException {
        if (!value.matches("[0-9a-f]{64}")) throw new IOException("Unexpected Docker Worker ID");
        return value;
    }

    private static ProcessBuilder builder(String... args) throws IOException {
        if (!CLI.toRealPath().equals(CLI) || !MerchantLedger.hex(MerchantLedger.hash(Files.readAllBytes(CLI))).equals(CLI_SHA))
            throw new IOException("Docker CLI identity mismatch");
        List<String> actual = new ArrayList<>(List.of(CLI.toString(), "--host", ENDPOINT));
        actual.addAll(List.of(args));
        ProcessBuilder builder = new ProcessBuilder(actual).redirectError(ProcessBuilder.Redirect.DISCARD);
        builder.environment().clear();
        builder.environment().put("SystemRoot", "C:\\Windows");
        builder.environment().put("WINDIR", "C:\\Windows");
        return builder;
    }

    private String command(int seconds, String... args) throws Exception {
        long started = System.nanoTime();
        try { return runner.run(seconds, args); }
        finally {
            org.slf4j.LoggerFactory.getLogger(DockerMerchantWorker.class)
                    .debug("NEXT50_DOCKER_CLI {} {}",args[0],TimeUnit.NANOSECONDS.toMicros(System.nanoTime()-started));
        }
    }

    static String nativeCommand(int seconds, String... args) throws Exception {
        Process process = builder(args).start();
        FutureTask<byte[]> output = new FutureTask<>(() -> process.getInputStream().readNBytes(32769));
        Thread reader = new Thread(output, "merchant-docker-metadata");
        reader.setDaemon(true);
        reader.start();
        try {
            process.getOutputStream().close();
            if (!process.waitFor(seconds, TimeUnit.SECONDS) || process.exitValue() != 0)
                throw new IOException("Docker command failed or outcome unknown: " + args[0]);
            byte[] bytes = output.get(1, TimeUnit.SECONDS);
            if (bytes.length > 32768) throw new IOException("Docker metadata exceeds bound");
            return new String(bytes, StandardCharsets.UTF_8).strip();
        } finally {
            if (process.isAlive()) process.destroyForcibly();
        }
    }
}
