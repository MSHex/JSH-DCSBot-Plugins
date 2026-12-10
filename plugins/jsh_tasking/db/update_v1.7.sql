-- jsh_tasking 1.7 -> 1.8: flight packages. jsh_tasking_leads (per-tasking
-- wingleads) is no longer read; it is left in place, not dropped.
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
    PRIMARY KEY (flight_id, seat),
    UNIQUE (flight_id, discord_id),
    FOREIGN KEY (week, event, discord_id) REFERENCES jsh_tasking_pilots (week, event, discord_id)
        ON UPDATE CASCADE ON DELETE CASCADE
);
