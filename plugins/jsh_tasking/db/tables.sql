-- The tasking itself: one row. Carried over every week until an admin edits it.
CREATE TABLE IF NOT EXISTS jsh_tasking_state (
    id INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    week DATE,
    body JSONB NOT NULL DEFAULT '{}'::jsonb,
    markers JSONB NOT NULL DEFAULT '{}'::jsonb,
    message_id BIGINT,
    channel_id BIGINT,
    updated_by BIGINT,
    updated_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
-- Sign-ups, per week. A new week starts empty.
CREATE TABLE IF NOT EXISTS jsh_tasking_pilots (
    week DATE NOT NULL,
    discord_id BIGINT NOT NULL,
    name TEXT NOT NULL,
    taskings TEXT[] NOT NULL DEFAULT '{}',
    tentative BOOLEAN NOT NULL DEFAULT FALSE,
    declined BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (week, discord_id)
);
CREATE TABLE IF NOT EXISTS jsh_tasking_roles (
    week DATE NOT NULL,
    discord_id BIGINT NOT NULL,
    role TEXT NOT NULL,
    PRIMARY KEY (week, discord_id, role),
    FOREIGN KEY (week, discord_id) REFERENCES jsh_tasking_pilots (week, discord_id)
        ON UPDATE CASCADE ON DELETE CASCADE
);
-- One winglead per tasking (SEAD, CAP, ...) per week.
CREATE TABLE IF NOT EXISTS jsh_tasking_leads (
    week DATE NOT NULL,
    tasking TEXT NOT NULL,
    discord_id BIGINT NOT NULL,
    PRIMARY KEY (week, tasking),
    FOREIGN KEY (week, discord_id) REFERENCES jsh_tasking_pilots (week, discord_id)
        ON UPDATE CASCADE ON DELETE CASCADE
);
-- Persistent messages, reposted above the tasking on every weekly reset.
CREATE TABLE IF NOT EXISTS jsh_tasking_boards (
    id SERIAL PRIMARY KEY,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    message_id BIGINT,
    updated_by BIGINT,
    updated_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
-- Which scheduled jobs (reset / ping / reminder) have run for which week.
CREATE TABLE IF NOT EXISTS jsh_tasking_runs (
    week DATE NOT NULL,
    job TEXT NOT NULL,
    ran_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    PRIMARY KEY (week, job)
);
