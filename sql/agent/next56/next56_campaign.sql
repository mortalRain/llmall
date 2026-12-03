-- Apply to the NEXT56 isolated MySQL fixture only.
CREATE TABLE `llmall-promotion`.next56_campaign (
    proposal_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY,
    voucher_id BIGINT UNSIGNED NOT NULL UNIQUE,
    shop_id BIGINT NOT NULL,
    proposal_version INT NOT NULL,
    proposal_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    starts_at DATETIME NOT NULL,
    ends_at DATETIME NOT NULL,
    CHECK (ends_at > starts_at)
) ENGINE=InnoDB;
