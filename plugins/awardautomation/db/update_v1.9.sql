-- 1.9 -> 1.10: take credits back when an automatic award is revoked.
--
-- award_granted_at is the granted_at of the logbook_pilot_awards row an
-- automatic award created, so /award revoke (which deletes that row) can be
-- matched. revoked_at / revoked_amount record the reversal.
ALTER TABLE awardautomation_ledger ADD COLUMN IF NOT EXISTS award_granted_at TIMESTAMP;
ALTER TABLE awardautomation_ledger ADD COLUMN IF NOT EXISTS revoked_at TIMESTAMP;
ALTER TABLE awardautomation_ledger ADD COLUMN IF NOT EXISTS revoked_amount INTEGER NOT NULL DEFAULT 0;

-- Existing awards: pair each ledger row with the pilot's automatic logbook
-- rows of the same award (granted_by IS NULL), oldest with oldest.
WITH l AS (
    SELECT id, player_ucid, award_id,
           row_number() OVER (PARTITION BY player_ucid, award_id ORDER BY id) AS rn
    FROM awardautomation_ledger
    WHERE award_granted_at IS NULL AND revoked_at IS NULL
), a AS (
    SELECT player_ucid, award_id, granted_at,
           row_number() OVER (PARTITION BY player_ucid, award_id ORDER BY granted_at) AS rn
    FROM logbook_pilot_awards
    WHERE granted_by IS NULL
)
UPDATE awardautomation_ledger t
SET award_granted_at = a.granted_at
FROM l JOIN a USING (player_ucid, award_id, rn)
WHERE t.id = l.id;

-- Ledger rows whose award was already revoked before 1.10 are marked as such
-- WITHOUT taking credits back: no retroactive deductions on upgrade.
UPDATE awardautomation_ledger
SET revoked_at = NOW() AT TIME ZONE 'utc', revoked_amount = 0
WHERE award_granted_at IS NULL AND revoked_at IS NULL;
