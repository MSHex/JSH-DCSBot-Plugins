-- jsh_tasking 1.9 -> 1.10: a multicrew aircraft's crew share one flight seat;
-- a pilot can close their aircraft to crew; flights get an intraflight radio.
ALTER TABLE jsh_tasking_flight_seats ADD COLUMN IF NOT EXISTS position TEXT NOT NULL DEFAULT '';
-- Seats taken before 1.10 by a crew-position module ("AH-64D CPG") get their position.
UPDATE jsh_tasking_flight_seats
SET position = substring(aircraft FROM '(?i)\s(pilot|cpg|rio|wso|gunner|operator|navigator|nav|copilot|co-pilot)$')
WHERE position = '' AND aircraft ~* '\s(pilot|cpg|rio|wso|gunner|operator|navigator|nav|copilot|co-pilot)$';
ALTER TABLE jsh_tasking_flight_seats DROP CONSTRAINT IF EXISTS jsh_tasking_flight_seats_pkey;
ALTER TABLE jsh_tasking_flight_seats ADD PRIMARY KEY (flight_id, seat, position);
ALTER TABLE jsh_tasking_flight_seats ADD COLUMN IF NOT EXISTS closed BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE jsh_tasking_flights ADD COLUMN IF NOT EXISTS radio TEXT NOT NULL DEFAULT '';
