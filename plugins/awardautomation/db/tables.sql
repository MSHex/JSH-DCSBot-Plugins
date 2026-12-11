CREATE TABLE IF NOT EXISTS awardautomation_state (
    player_ucid TEXT NOT NULL,
    rule_key TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('collecting', 'awarded_locked')),
    cycle_number INTEGER NOT NULL DEFAULT 1 CHECK (cycle_number > 0),
    last_awarded_at TIMESTAMP,
    last_reset_at TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    PRIMARY KEY (player_ucid, rule_key),
    FOREIGN KEY (player_ucid) REFERENCES players (ucid) ON UPDATE CASCADE ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS awardautomation_ledger (
    id BIGSERIAL PRIMARY KEY,
    player_ucid TEXT NOT NULL,
    rule_key TEXT NOT NULL,
    cycle_number INTEGER NOT NULL CHECK (cycle_number > 0),
    award_id INTEGER NOT NULL,
    campaign_id INTEGER NOT NULL,
    configured_credit_reward INTEGER NOT NULL CHECK (configured_credit_reward >= 0),
    credited_amount INTEGER NOT NULL CHECK (credited_amount >= 0),
    old_credits INTEGER NOT NULL,
    new_credits INTEGER NOT NULL,
    granted_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    award_granted_at TIMESTAMP,                     -- the logbook_pilot_awards row it created
    revoked_at TIMESTAMP,                           -- set when that row was revoked
    revoked_amount INTEGER NOT NULL DEFAULT 0,      -- credits taken back
    UNIQUE (player_ucid, rule_key, cycle_number),
    FOREIGN KEY (player_ucid) REFERENCES players (ucid) ON UPDATE CASCADE ON DELETE CASCADE,
    FOREIGN KEY (award_id) REFERENCES logbook_awards (id) ON DELETE CASCADE,
    FOREIGN KEY (campaign_id) REFERENCES campaigns (id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_awardautomation_ledger_player
    ON awardautomation_ledger (player_ucid, granted_at DESC);

CREATE INDEX IF NOT EXISTS idx_awardautomation_statistics_player_mission
    ON statistics (player_ucid, mission_id);

-- The server each configured name last resolved to, so a server whose DCS is
-- stopped (an agent node's instance is then in neither servers nor the bot)
-- still counts.
CREATE TABLE IF NOT EXISTS awardautomation_selectors (
    selector TEXT PRIMARY KEY,
    server_name TEXT NOT NULL,
    resolved_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    FOREIGN KEY (server_name) REFERENCES servers (server_name) ON UPDATE CASCADE ON DELETE CASCADE
);

-- Logbook awards and qualifications already announced in the channel (or
-- recorded as old news on the first run), so each is posted once.
CREATE TABLE IF NOT EXISTS awardautomation_announced (
    kind TEXT NOT NULL,                 -- 'award' or 'qualification'
    player_ucid TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    granted_at TIMESTAMP NOT NULL,
    posted BOOLEAN NOT NULL DEFAULT TRUE,
    announced_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    PRIMARY KEY (kind, player_ucid, item_id, granted_at),
    FOREIGN KEY (player_ucid) REFERENCES players (ucid) ON UPDATE CASCADE ON DELETE CASCADE
);
-- A kind is listed here once its existing rows were baselined.
CREATE TABLE IF NOT EXISTS awardautomation_announce_started (kind TEXT PRIMARY KEY);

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
