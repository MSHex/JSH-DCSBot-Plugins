-- jsh_ranks 1.10 -> 1.11
-- Pilots who asked not to be pinged by their rank-up announcement
-- (/rankup-ping off). The announcement is still posted.
CREATE TABLE IF NOT EXISTS jsh_ranks_ping_off (
    discord_id BIGINT PRIMARY KEY,
    set_at TIMESTAMP NOT NULL DEFAULT (timezone('utc'::text, now()))
);
