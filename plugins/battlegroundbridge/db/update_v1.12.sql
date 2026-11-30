-- 1.12 -> 1.13: threat rings around reports placed on the Battleground website.
--
-- The ring is the bridge's own row, kind 'webring'. source_geometry_id is the
-- website report it belongs to (no foreign key: the website can delete it at
-- any time), and `declined` remembers a ring somebody deleted by hand, so it
-- is not drawn straight back.

ALTER TABLE bgb_items DROP CONSTRAINT IF EXISTS bgb_items_kind_check;
ALTER TABLE bgb_items ADD CONSTRAINT bgb_items_kind_check
    CHECK (kind IN ('intel', 'drawing', 'ring', 'webring'));

ALTER TABLE bgb_items ADD COLUMN IF NOT EXISTS source_geometry_id INTEGER;
ALTER TABLE bgb_items ADD COLUMN IF NOT EXISTS declined BOOLEAN NOT NULL DEFAULT false;

CREATE INDEX IF NOT EXISTS bgb_items_source_idx
    ON bgb_items (server_name, source_geometry_id) WHERE kind = 'webring';
