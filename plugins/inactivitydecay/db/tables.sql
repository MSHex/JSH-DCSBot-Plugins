CREATE TABLE IF NOT EXISTS inactivitydecay_state (
    campaign_id INTEGER NOT NULL,
    discord_id BIGINT NOT NULL,
    player_ucid TEXT NOT NULL,
    payload JSONB NOT NULL,
    updated_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    PRIMARY KEY (campaign_id, discord_id),
    FOREIGN KEY (player_ucid) REFERENCES players (ucid) ON UPDATE CASCADE ON DELETE CASCADE,
    FOREIGN KEY (campaign_id) REFERENCES campaigns (id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS inactivitydecay_leave (
    campaign_id INTEGER NOT NULL,
    discord_id BIGINT NOT NULL,
    until_at TIMESTAMP,
    reason TEXT NOT NULL,
    granted_by BIGINT NOT NULL,
    PRIMARY KEY (campaign_id, discord_id),
    FOREIGN KEY (campaign_id) REFERENCES campaigns (id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS inactivitydecay_ledger (
    id BIGSERIAL PRIMARY KEY,
    campaign_id INTEGER NOT NULL,
    discord_id BIGINT NOT NULL,
    player_ucid TEXT NOT NULL,
    episode TEXT NOT NULL,
    kind TEXT NOT NULL,
    period INTEGER NOT NULL,
    rank_group TEXT NOT NULL,
    activity_at TIMESTAMP NOT NULL,
    due_at TIMESTAMP,
    old_points INTEGER,
    new_points INTEGER,
    message TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    dm_done BOOLEAN NOT NULL DEFAULT FALSE,
    staff_done BOOLEAN NOT NULL DEFAULT FALSE,
    dm_status TEXT,
    display_name TEXT,
    username TEXT,
    UNIQUE (campaign_id, discord_id, episode, kind, period),
    -- No FK on player_ucid: this is the audit trail, and staff events (leave,
    -- resume, reinstate) are recorded with an empty UCID.
    FOREIGN KEY (campaign_id) REFERENCES campaigns (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS inactivitydecay_pending_notices
    ON inactivitydecay_ledger (id) WHERE NOT dm_done OR NOT staff_done;
