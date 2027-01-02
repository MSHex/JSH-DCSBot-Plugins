-- One row per suggested commendation and its vote.
CREATE TABLE IF NOT EXISTS jsh_commend_nominations (
    id SERIAL PRIMARY KEY,
    nominee BIGINT NOT NULL,              -- Discord member id
    nominator BIGINT NOT NULL,            -- Discord member id
    reason TEXT NOT NULL,
    event_date DATE NOT NULL,             -- the Friday or Sunday it happened
    channel_id BIGINT,
    message_id BIGINT,
    status TEXT NOT NULL DEFAULT 'open',  -- open, passed, rejected, vetoed, expired, withdrawn
    vetoed_by BIGINT,
    created_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    closes_at TIMESTAMP NOT NULL,
    closed_at TIMESTAMP,
    strike INTEGER,                       -- which strike it was, once passed
    medal_due BOOLEAN NOT NULL DEFAULT FALSE, -- passed and its run complete: a medal is to be picked
    medal TEXT,                           -- picked by an O-10 / O-11 once due
    medal_by BIGINT
);
CREATE INDEX IF NOT EXISTS idx_jsh_commend_nominations_open
    ON jsh_commend_nominations (status, closes_at);
CREATE INDEX IF NOT EXISTS idx_jsh_commend_nominations_nominee
    ON jsh_commend_nominations (nominee);

CREATE TABLE IF NOT EXISTS jsh_commend_votes (
    nomination_id INTEGER NOT NULL,
    voter BIGINT NOT NULL,
    vote TEXT NOT NULL,                   -- yay, nay, abstain
    voted_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    PRIMARY KEY (nomination_id, voter),
    FOREIGN KEY (nomination_id) REFERENCES jsh_commend_nominations (id) ON UPDATE CASCADE ON DELETE CASCADE
);

-- A pilot's current run of passed votes, when `strikes` is above 1.
CREATE TABLE IF NOT EXISTS jsh_commend_runs (
    nominee BIGINT PRIMARY KEY,
    started_at TIMESTAMP NOT NULL,
    strikes INTEGER NOT NULL
);
