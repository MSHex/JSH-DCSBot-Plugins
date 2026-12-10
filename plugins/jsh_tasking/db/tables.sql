-- One row per event (Friday, Sunday, ...). Carried over every week until an admin edits it.
CREATE TABLE IF NOT EXISTS jsh_tasking_state (
    event TEXT PRIMARY KEY,
    week DATE,
    body JSONB NOT NULL DEFAULT '{}'::jsonb,
    markers JSONB NOT NULL DEFAULT '{}'::jsonb,
    message_id BIGINT,
    channel_id BIGINT,
    updated_by BIGINT,
    updated_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
-- Sign-ups, per week and event. A new week starts empty.
-- `tentative` is shown as "Unsure"; `taskings` is unused since 1.2 (see roles).
CREATE TABLE IF NOT EXISTS jsh_tasking_pilots (
    week DATE NOT NULL,
    event TEXT NOT NULL DEFAULT '',
    discord_id BIGINT NOT NULL,
    name TEXT NOT NULL,
    taskings TEXT[] NOT NULL DEFAULT '{}',
    tentative BOOLEAN NOT NULL DEFAULT FALSE,
    declined BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (week, event, discord_id)
);
-- One row per aircraft or support role, with the taskings flown in it.
CREATE TABLE IF NOT EXISTS jsh_tasking_roles (
    week DATE NOT NULL,
    event TEXT NOT NULL DEFAULT '',
    discord_id BIGINT NOT NULL,
    role TEXT NOT NULL,
    taskings TEXT[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (week, event, discord_id, role),
    FOREIGN KEY (week, event, discord_id) REFERENCES jsh_tasking_pilots (week, event, discord_id)
        ON UPDATE CASCADE ON DELETE CASCADE
);
-- One winglead per tasking (SEAD, CAP, ...) per event per week.
CREATE TABLE IF NOT EXISTS jsh_tasking_leads (
    week DATE NOT NULL,
    event TEXT NOT NULL DEFAULT '',
    tasking TEXT NOT NULL,
    discord_id BIGINT NOT NULL,
    PRIMARY KEY (week, event, tasking),
    FOREIGN KEY (week, event, discord_id) REFERENCES jsh_tasking_pilots (week, event, discord_id)
        ON UPDATE CASCADE ON DELETE CASCADE
);
-- Persistent messages, reposted above the taskings on every weekly reset.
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
-- Missions, managed from Discord (/tasking-mission). Each carries its briefing:
-- a subtitle and sections [{"heading": ..., "text": ...}] in Discord markdown.
-- Events pick missions by name (jsh_tasking_state.body -> missions).
CREATE TABLE IF NOT EXISTS jsh_tasking_missions (
    name TEXT PRIMARY KEY,
    subtitle TEXT NOT NULL DEFAULT '',
    sections JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_by BIGINT,
    updated_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);

-- Flight packages: 1-4 pilots under one callsign, seat 1 the flight lead.
-- A pilot may hold one seat in each of several flights. Per week and event,
-- like sign-ups; a seat goes with its pilot's sign-up.
CREATE TABLE IF NOT EXISTS jsh_tasking_flights (
    id SERIAL PRIMARY KEY,
    week DATE NOT NULL,
    event TEXT NOT NULL,
    taskings TEXT[] NOT NULL,
    primary_role TEXT NOT NULL,
    callsign TEXT NOT NULL,
    number INTEGER NOT NULL,
    same_type BOOLEAN NOT NULL DEFAULT FALSE,   -- Similar: every seat flies the lead's type
    radio TEXT NOT NULL DEFAULT '',                -- intraflight: '251.000 MHz' or '12 CH'
    created_by BIGINT,
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    UNIQUE (week, event, callsign, number)
);
CREATE TABLE IF NOT EXISTS jsh_tasking_flight_seats (
    flight_id INTEGER NOT NULL REFERENCES jsh_tasking_flights (id) ON DELETE CASCADE,
    seat SMALLINT NOT NULL CHECK (seat BETWEEN 1 AND 4),
    week DATE NOT NULL,
    event TEXT NOT NULL,
    discord_id BIGINT NOT NULL,
    aircraft TEXT NOT NULL,
    -- A multicrew aircraft's crew share its seat, one per position
    -- ('Pilot', 'CPG', 'RIO', ...); '' for a single-seater.
    position TEXT NOT NULL DEFAULT '',
    closed BOOLEAN NOT NULL DEFAULT FALSE,         -- the pilot flies without a human back-seater
    PRIMARY KEY (flight_id, seat, position),
    UNIQUE (flight_id, discord_id),
    FOREIGN KEY (week, event, discord_id) REFERENCES jsh_tasking_pilots (week, event, discord_id)
        ON UPDATE CASCADE ON DELETE CASCADE
);
