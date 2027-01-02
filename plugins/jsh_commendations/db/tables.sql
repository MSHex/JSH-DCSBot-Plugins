-- One row per suggested commendation and its vote.
CREATE TABLE IF NOT EXISTS jsh_commend_nominations (
    id SERIAL PRIMARY KEY,
    nominee BIGINT NOT NULL,              -- Discord member id
    nominator BIGINT NOT NULL,            -- Discord member id; may not vote
    reason TEXT NOT NULL,
    channel_id BIGINT,
    message_id BIGINT,
    status TEXT NOT NULL DEFAULT 'open',  -- open, passed, rejected, expired, withdrawn
    created_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    closes_at TIMESTAMP NOT NULL,
    closed_at TIMESTAMP,
    strike INTEGER                        -- which strike it was, once passed
);
CREATE INDEX IF NOT EXISTS idx_jsh_commend_nominations_open
    ON jsh_commend_nominations (status, closes_at);
CREATE INDEX IF NOT EXISTS idx_jsh_commend_nominations_nominee
    ON jsh_commend_nominations (nominee);

CREATE TABLE IF NOT EXISTS jsh_commend_votes (
    nomination_id INTEGER NOT NULL,
    voter BIGINT NOT NULL,
    yay BOOLEAN NOT NULL,
    voted_at TIMESTAMP NOT NULL DEFAULT (NOW() AT TIME ZONE 'utc'),
    PRIMARY KEY (nomination_id, voter),
    FOREIGN KEY (nomination_id) REFERENCES jsh_commend_nominations (id) ON UPDATE CASCADE ON DELETE CASCADE
);

-- A pilot's current run of passed nominations. Deleted when it completes.
CREATE TABLE IF NOT EXISTS jsh_commend_runs (
    nominee BIGINT PRIMARY KEY,
    started_at TIMESTAMP NOT NULL,
    strikes INTEGER NOT NULL
);
