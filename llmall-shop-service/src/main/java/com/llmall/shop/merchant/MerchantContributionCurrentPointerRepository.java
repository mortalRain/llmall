package com.llmall.shop.merchant;

import java.sql.Connection;
import java.sql.SQLException;
import java.util.UUID;

final class MerchantContributionCurrentPointerRepository {
    boolean isCurrent(Connection connection, long shop, UUID publication) throws SQLException {
        try (var statement=connection.prepareStatement(
                "SELECT publication_id FROM contribution.contribution_current_pointer WHERE shop_id=?")) {
            statement.setQueryTimeout(3);
            statement.setLong(1,shop);
            try (var result=statement.executeQuery()) {
                return result.next() && publication.equals(result.getObject(1,UUID.class));
            }
        }
    }
}
