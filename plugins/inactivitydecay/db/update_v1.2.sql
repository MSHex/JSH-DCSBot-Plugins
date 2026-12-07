ALTER TABLE inactivitydecay_ledger ADD COLUMN IF NOT EXISTS dm_status TEXT;
ALTER TABLE inactivitydecay_ledger ADD COLUMN IF NOT EXISTS display_name TEXT;
ALTER TABLE inactivitydecay_ledger ADD COLUMN IF NOT EXISTS username TEXT;
UPDATE inactivitydecay_ledger SET dm_done=TRUE, dm_status=COALESCE(dm_status,'suppressed')
WHERE NOT dm_done AND kind NOT IN ('warn_first','warn_removal','warn_entry');
UPDATE inactivitydecay_ledger SET staff_done=TRUE
WHERE NOT staff_done AND kind NOT IN
    ('warn_first','warn_removal','warn_entry','deduct','removed','stopped','leave_start','leave_end');
