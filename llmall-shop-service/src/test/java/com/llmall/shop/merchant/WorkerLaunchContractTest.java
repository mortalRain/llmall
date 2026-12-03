package com.llmall.shop.merchant;

import java.nio.file.Path;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.springframework.mock.env.MockEnvironment;
import static org.junit.jupiter.api.Assertions.*;

class WorkerLaunchContractTest {
    @Test
    void productionCommandUsesOneFixedEntryAndNoTaskArguments() {
        ProcessBuilder launch = MerchantSupervisor.fixedWorker();
        assertEquals(List.of("C:\\Program Files\\PowerShell\\7\\pwsh.exe", "-NoProfile", "-NonInteractive",
                "-File", Path.of("C:\\Program Files\\llmall-worker").resolve("Launch-Worker.ps1").toString()),
                launch.command());
        assertEquals(Path.of("C:\\Program Files\\llmall-worker").toFile(), launch.directory());
    }

    @Test
    void oldInterpreterAndLiveSettingsRefuseBeforeServiceInitialization() {
        for (String name : List.of("python", "worker-script", "model-live-enabled")) {
            MockEnvironment settings = new MockEnvironment()
                    .withProperty("llmall.merchant-agent." + name, "true");
            assertThrows(IllegalArgumentException.class, () -> new MerchantSupervisor(settings));
        }
    }
}
