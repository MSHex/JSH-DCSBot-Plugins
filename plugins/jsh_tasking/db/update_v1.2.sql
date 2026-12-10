-- jsh_tasking 1.2 -> 1.3: the Package Planner role is now called Game Master.
-- Existing sign-ups move with it (the button keeps its id, so old posts still work).
UPDATE jsh_tasking_roles r SET role = 'Game Master'
WHERE role = 'Package Planner'
  AND NOT EXISTS (SELECT 1 FROM jsh_tasking_roles g
                  WHERE g.week = r.week AND g.event = r.event AND g.discord_id = r.discord_id
                    AND g.role = 'Game Master');
DELETE FROM jsh_tasking_roles WHERE role = 'Package Planner';
