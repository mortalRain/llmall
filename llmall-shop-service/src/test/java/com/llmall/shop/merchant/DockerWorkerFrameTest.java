package com.llmall.shop.merchant;

import org.junit.jupiter.api.Test;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.lang.reflect.InvocationTargetException;
import java.nio.charset.StandardCharsets;

import static org.junit.jupiter.api.Assertions.*;

class DockerWorkerFrameTest {
    private static Object read(String text, int[] used) throws Throwable {
        var method = MerchantSupervisor.class.getDeclaredMethod("readFrame", java.io.InputStream.class, int[].class);
        method.setAccessible(true);
        try {
            return method.invoke(null, new ByteArrayInputStream(text.getBytes(StandardCharsets.UTF_8)), used);
        } catch (InvocationTargetException failure) {
            throw failure.getCause();
        }
    }

    @Test void validObjectAndCleanEof() throws Throwable {
        assertNotNull(read("{\"kind\":\"tool\",\"shop\":\"101\"}\n", new int[]{0}));
        assertNull(read("", new int[]{0}));
    }

    @Test void rejectsTruncationAndNonObjects() {
        assertThrows(IOException.class, () -> read("{\"kind\":\"tool\"}", new int[]{0}));
        assertThrows(IOException.class, () -> read("[{}]\n", new int[]{0}));
    }

    @Test void rejectsDuplicateKeysAndTrailingData() {
        assertThrows(IOException.class, () -> read("{\"kind\":\"tool\",\"kind\":\"result\"}\n", new int[]{0}));
        assertThrows(IOException.class, () -> read("{} {}\n", new int[]{0}));
    }

    @Test void enforcesAggregateOutputBudget() throws Throwable {
        assertNotNull(read("{}\n", new int[]{299_997}));
        assertThrows(IOException.class, () -> read("{}\n", new int[]{299_998}));
    }
}
