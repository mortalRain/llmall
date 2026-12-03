package com.llmall.shop.merchant;

import java.sql.Connection;
import java.sql.SQLException;
import java.util.UUID;

/** One advisory transaction per lifecycle operation, independent of durable ledger commits. */
final class DockerWorkerLedger {
    private DockerWorkerLedger() {}

    static boolean guard(Connection connection, UUID generation) throws SQLException {
        connection.setAutoCommit(false);
        try (var select = connection.prepareStatement(
                "SELECT pg_try_advisory_xact_lock(hashtextextended('merchant-docker:'||?::text,0))")) {
            select.setObject(1, generation);
            try (var row = select.executeQuery()) {
                return row.next() && row.getBoolean(1);
            }
        }
    }
}
