-- awardautomation 1.15 -> 1.16
-- Server-boost system messages seen in boosts.channel.
CREATE TABLE IF NOT EXISTS awardautomation_boost_messages (
    message_id BIGINT PRIMARY KEY,
    discord_id BIGINT NOT NULL,
    boosts INTEGER NOT NULL DEFAULT 1,
    posted_at TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_awardautomation_boost_messages_member
    ON awardautomation_boost_messages (discord_id);
-- An admin's /awardautomation boosts correction, for one run of boosting.
CREATE TABLE IF NOT EXISTS awardautomation_boost_override (
    discord_id BIGINT PRIMARY KEY,
    boosts INTEGER NOT NULL,
    premium_since TIMESTAMP
);
