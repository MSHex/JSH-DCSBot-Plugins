-- jsh_tasking 1.1 -> 1.2: one tasking per event (Friday, Sunday, ...) and
-- taskings per aircraft. The existing tasking becomes event '' here; the
-- plugin renames it to the first configured event on start, sign-ups and
-- live message included.

-- State: keyed by event instead of the single id = 1 row.
ALTER TABLE jsh_tasking_state ADD COLUMN IF NOT EXISTS event TEXT;
UPDATE jsh_tasking_state SET event = '' WHERE event IS NULL;
ALTER TABLE jsh_tasking_state DROP CONSTRAINT IF EXISTS jsh_tasking_state_pkey;
ALTER TABLE jsh_tasking_state DROP CONSTRAINT IF EXISTS jsh_tasking_state_id_check;
ALTER TABLE jsh_tasking_state DROP COLUMN IF EXISTS id;
ALTER TABLE jsh_tasking_state ALTER COLUMN event SET NOT NULL;
ALTER TABLE jsh_tasking_state ADD PRIMARY KEY (event);

-- Sign-ups: event joins every key.
ALTER TABLE jsh_tasking_roles DROP CONSTRAINT IF EXISTS jsh_tasking_roles_week_discord_id_fkey;
ALTER TABLE jsh_tasking_leads DROP CONSTRAINT IF EXISTS jsh_tasking_leads_week_discord_id_fkey;
ALTER TABLE jsh_tasking_roles DROP CONSTRAINT IF EXISTS jsh_tasking_roles_pilot_fkey;   -- a re-run
ALTER TABLE jsh_tasking_leads DROP CONSTRAINT IF EXISTS jsh_tasking_leads_pilot_fkey;
ALTER TABLE jsh_tasking_pilots ADD COLUMN IF NOT EXISTS event TEXT NOT NULL DEFAULT '';
ALTER TABLE jsh_tasking_roles ADD COLUMN IF NOT EXISTS event TEXT NOT NULL DEFAULT '';
ALTER TABLE jsh_tasking_leads ADD COLUMN IF NOT EXISTS event TEXT NOT NULL DEFAULT '';

ALTER TABLE jsh_tasking_pilots DROP CONSTRAINT IF EXISTS jsh_tasking_pilots_pkey;
ALTER TABLE jsh_tasking_pilots ADD PRIMARY KEY (week, event, discord_id);
ALTER TABLE jsh_tasking_roles DROP CONSTRAINT IF EXISTS jsh_tasking_roles_pkey;
ALTER TABLE jsh_tasking_roles ADD PRIMARY KEY (week, event, discord_id, role);
ALTER TABLE jsh_tasking_leads DROP CONSTRAINT IF EXISTS jsh_tasking_leads_pkey;
ALTER TABLE jsh_tasking_leads ADD PRIMARY KEY (week, event, tasking);

ALTER TABLE jsh_tasking_roles ADD CONSTRAINT jsh_tasking_roles_pilot_fkey
    FOREIGN KEY (week, event, discord_id) REFERENCES jsh_tasking_pilots (week, event, discord_id)
    ON UPDATE CASCADE ON DELETE CASCADE;
ALTER TABLE jsh_tasking_leads ADD CONSTRAINT jsh_tasking_leads_pilot_fkey
    FOREIGN KEY (week, event, discord_id) REFERENCES jsh_tasking_pilots (week, event, discord_id)
    ON UPDATE CASCADE ON DELETE CASCADE;

-- Taskings move from the pilot onto each aircraft: existing sign-ups keep
-- theirs on every aircraft they picked (support roles carry none).
ALTER TABLE jsh_tasking_roles ADD COLUMN IF NOT EXISTS taskings TEXT[] NOT NULL DEFAULT '{}';
UPDATE jsh_tasking_roles r SET taskings = p.taskings
FROM jsh_tasking_pilots p
WHERE p.week = r.week AND p.event = r.event AND p.discord_id = r.discord_id
  AND r.role NOT IN ('GCI', 'Blue Tactical Commander', 'Package Planner');
