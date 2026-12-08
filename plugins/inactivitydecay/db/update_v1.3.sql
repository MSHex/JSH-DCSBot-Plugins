-- 1.3 -> 1.4: foreign keys, per the DCSServerBot plugin guide.
--
-- A UCID change in players now carries into these tables (ON UPDATE CASCADE),
-- and deleting a player or a campaign removes their rows. NOT VALID: existing
-- rows are not re-checked, so an orphan left by an earlier version cannot stop
-- the upgrade; new and updated rows are checked, and the cascades apply to all.
-- Rerunnable: each constraint is added only if it is not there yet.
DO $$
DECLARE c record;
BEGIN
  FOR c IN SELECT * FROM (VALUES
      ('inactivitydecay_state',  'inactivitydecay_state_player_ucid_fkey',
       'FOREIGN KEY (player_ucid) REFERENCES players (ucid) ON UPDATE CASCADE ON DELETE CASCADE'),
      ('inactivitydecay_state',  'inactivitydecay_state_campaign_id_fkey',
       'FOREIGN KEY (campaign_id) REFERENCES campaigns (id) ON DELETE CASCADE'),
      ('inactivitydecay_leave',  'inactivitydecay_leave_campaign_id_fkey',
       'FOREIGN KEY (campaign_id) REFERENCES campaigns (id) ON DELETE CASCADE'),
      ('inactivitydecay_ledger', 'inactivitydecay_ledger_player_ucid_fkey',
       'FOREIGN KEY (player_ucid) REFERENCES players (ucid) ON UPDATE CASCADE ON DELETE CASCADE'),
      ('inactivitydecay_ledger', 'inactivitydecay_ledger_campaign_id_fkey',
       'FOREIGN KEY (campaign_id) REFERENCES campaigns (id) ON DELETE CASCADE')
  ) AS v(tbl, name, def)
  LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = c.name) THEN
      EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I %s NOT VALID', c.tbl, c.name, c.def);
    END IF;
  END LOOP;
END $$;
