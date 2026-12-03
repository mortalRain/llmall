package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.sql.SQLException;
import java.util.UUID;

final class MerchantContributionPublicationRepository {
    static final class Publication {
        final UUID id;
        final JsonNode ledger;
        final ObjectNode metadata;
        final String payloadHash;
        final String sourceHash;
        final String sourceCheckpoint;

        Publication(UUID id,JsonNode ledger,ObjectNode metadata,String payloadHash,String sourceHash,String sourceCheckpoint) {
            this.id=id;
            this.ledger=ledger;
            this.metadata=metadata;
            this.payloadHash=payloadHash;
            this.sourceHash=sourceHash;
            this.sourceCheckpoint=sourceCheckpoint;
        }
    }

    Publication find(Connection connection,UUID task,long shop) throws SQLException {
        String sql="SELECT publication_id,report_hash,checkpoint_id,report_version,review_version,review_hash,"
                +"ledger_hash,payload_canonical,payload_hash,source_ledger_report_hash,source_ledger_checkpoint_id,created_at "
                +"FROM contribution.contribution_ledger_publication WHERE task_id=? AND shop_id=? AND ledger_version=?";
        try (var statement=connection.prepareStatement(sql)) {
            statement.setQueryTimeout(3);
            statement.setObject(1,task);
            statement.setLong(2,shop);
            statement.setString(3,MerchantContributionReadService.LEDGER);
            try (var row=statement.executeQuery()) {
                if (!row.next()) return null;
                byte[] payload=row.getBytes("payload_canonical");
                String payloadHash=row.getString("payload_hash");
                if (!MerchantLedger.hex(MerchantLedger.hash(payload)).equals(payloadHash))
                    throw MerchantContributionReadService.error("CONTRIBUTION_PAYLOAD_DIGEST_MISMATCH",422);
                JsonNode ledger=MerchantLedger.json(new String(payload,StandardCharsets.UTF_8));
                var metadata=MerchantLedger.JSON.createObjectNode().put("reportHash",row.getString("report_hash"))
                    .put("checkpointId",row.getString("checkpoint_id")).put("reportVersion",row.getLong("report_version"))
                    .put("reviewVersion",row.getLong("review_version")).put("reviewHash",row.getString("review_hash"))
                    .put("ledgerHash",row.getString("ledger_hash"))
                    .put("generatedAt",row.getTimestamp("created_at").toInstant().toString()).put("insight",Long.toString(shop));
                return new Publication(row.getObject("publication_id",UUID.class),ledger,metadata,payloadHash,
                        row.getString("source_ledger_report_hash"),row.getString("source_ledger_checkpoint_id"));
            }
        }
    }

    JsonNode publish(Connection connection,MerchantContributionPublicationService.Release release,
                     JsonNode ledger,UUID idempotencyKey) throws SQLException {
        byte[] canonical=MerchantContributionReadService.canonical(ledger).getBytes(StandardCharsets.UTF_8);
        try (var statement=connection.prepareStatement("SELECT contribution.publish(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")) {
            statement.setQueryTimeout(12);
            statement.setObject(1,release.taskId);
            statement.setLong(2,release.shopId);
            statement.setString(3,release.reportHash);
            statement.setObject(4,release.checkpoint);
            statement.setLong(5,release.version);
            statement.setLong(6,release.reviewVersion);
            statement.setString(7,release.reviewHash);
            statement.setString(8,ledger.path("ledgerHash").asText());
            statement.setString(9,release.sourceHash);
            statement.setString(10,release.sourceCheckpoint);
            statement.setBytes(11,canonical);
            statement.setString(12,MerchantLedger.hex(MerchantLedger.hash(canonical)));
            statement.setLong(13,release.generation);
            statement.setLong(14,release.fence);
            statement.setObject(15,idempotencyKey);
            try (var row=statement.executeQuery()) {
                if (!row.next()) throw new SQLException("Missing contribution publication receipt");
                return MerchantLedger.json(row.getString(1));
            }
        }
    }
}
