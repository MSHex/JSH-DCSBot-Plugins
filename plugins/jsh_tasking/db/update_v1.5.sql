-- jsh_tasking 1.5 -> 1.6: missions with their own briefings.
-- The plugin moves each event's old briefing onto a mission on start.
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
