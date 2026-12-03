package com.llmall.shop.merchant;

import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.core.env.Environment;
import java.sql.Connection;
import java.sql.SQLException;
import java.util.List;
import java.util.UUID;

/** Internal isolated publisher. Authority is provided by the controlled release runner. */
final class MerchantContributionPublicationService {
    interface Authority {
        Release verify(UUID task,long shop);
    }

    static final class Release {
        final UUID taskId,checkpoint;
        final long shopId,version,reviewVersion,generation,fence;
        final String reportHash,reviewHash,sourceHash,sourceCheckpoint,approvedLedgerHash;

        Release(UUID task, long shop, JsonNode receipt, long version,long reviewVersion,String reviewHash,
                String sourceHash,String sourceCheckpoint,String approvedLedgerHash) {
            this.taskId=task;
            this.shopId=shop;
            this.checkpoint=UUID.fromString(receipt.path("checkpointId").asText());
            this.reportHash=receipt.path("reportHash").asText();
            this.version=version;
            this.reviewVersion=reviewVersion;
            this.reviewHash=reviewHash;
            this.fence=receipt.path("fence").asLong(-1);
            this.generation=this.fence;
            this.sourceHash=sourceHash;
            this.sourceCheckpoint=sourceCheckpoint;
            this.approvedLedgerHash=approvedLedgerHash;
            if (!this.reportHash.matches("[0-9a-f]{64}") || !reviewHash.matches("[0-9a-f]{64}")
                    || !sourceHash.matches("[0-9a-f]{64}") || sourceCheckpoint.isBlank()
                    || !approvedLedgerHash.matches("[0-9a-f]{64}") || version<=0 || this.fence<=0 || reviewVersion<0)
                throw MerchantContributionReadService.error("CONTRIBUTION_RELEASE_INVALID",422);
        }
    }

    private final Authority authority;
    private final MerchantContributionPublicationRepository repository=new MerchantContributionPublicationRepository();

    MerchantContributionPublicationService(Environment env,Authority authority) {
        requireProfile(env);
        this.authority=authority;
    }

    static void requireProfile(Environment env) {
        if (!List.of(env.getActiveProfiles()).equals(List.of("wp13-isolated"))
             || !env.getProperty("llmall.merchant-agent.contribution-synthetic-enabled",Boolean.class,false))
            throw new IllegalStateException("SYNTHETIC_PUBLICATION_PROFILE_DENIED");
    }

    JsonNode publish(Connection transaction,UUID task,long shop,JsonNode ledger,UUID key) throws SQLException {
        if (transaction.getAutoCommit() || transaction.isReadOnly())
            throw new SQLException("Publication requires a writable transaction");
        Release release=authority.verify(task,shop);
        if (!release.taskId.equals(task) || release.shopId!=shop)
            throw MerchantContributionReadService.error("CONTRIBUTION_RELEASE_SCOPE",422);
        MerchantContributionReadService.verifyLedger(ledger,Long.toString(shop),release.approvedLedgerHash);
        if (!release.sourceHash.equals(ledger.at("/binding/reportHash").asText()) ||
                !release.sourceCheckpoint.equals(ledger.at("/binding/checkpointId").asText()))
            throw MerchantContributionReadService.error("CONTRIBUTION_SOURCE_ANCHOR_MISMATCH",422);
        return repository.publish(transaction,release,ledger,key);
    }
}
