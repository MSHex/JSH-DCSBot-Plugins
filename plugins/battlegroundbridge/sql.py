"""
Every SQL statement the bridge runs, as plain strings.

Kept in a module of its own with no imports at all, so the statements can be
executed against a real PostgreSQL instance by a test that has no psycopg,
no discord and no bot. That is not a stylistic choice: it is the only way the
SQL in this plugin gets verified in an environment where the driver cannot be
installed.

All parameterised. No string interpolation of values anywhere.
"""

# --------------------------------------------------------------- sessions

TOUCH_SESSION = """
    INSERT INTO bgb_sessions (server_name, mission_token, mission_name)
    VALUES (%s, %s, %s)
    ON CONFLICT (server_name, mission_token) DO UPDATE
       SET last_seen = timezone('utc'::text, now()),
           mission_name = COALESCE(EXCLUDED.mission_name, bgb_sessions.mission_name)
    RETURNING id, started_at
"""

LATEST_SESSION = """
    SELECT mission_token, mission_name, started_at
      FROM bgb_sessions
     WHERE server_name = %s
     ORDER BY last_seen DESC
     LIMIT 1
"""

# --------------------------------------------------------------- receipts
#
# Claimed inside the same transaction as the work it guards. If the transaction
# rolls back the claim rolls back with it, so a retry still runs; if it commits,
# the ON CONFLICT makes every later retry a no-op. Returning no row means
# "already done".
CLAIM_RECEIPT = """
    INSERT INTO bgb_receipts (server_name, mission_token, marker_id, sequence)
    VALUES (%s, %s, %s, %s)
    ON CONFLICT (server_name, mission_token, marker_id, sequence) DO NOTHING
    RETURNING processed_at
"""

# --------------------------------------------------------------- items

NEXT_GEOMETRY_ID = "SELECT nextval('bgb_geometry_id_seq')"

#: Locked for update: a concurrent delete-by-ID for the same marker must wait
#: rather than interleave with an update.
FIND_ITEM_BY_MARKER = """
    SELECT id, geometry_id, owner_ucid, owner_name, title, deleted_at
      FROM bgb_items
     WHERE server_name = %s AND mission_token = %s AND marker_id = %s
       AND kind = 'intel'
     FOR UPDATE
"""

#: Scoped to the server on purpose. An ID from another server must come back
#: empty, not be found and deleted.
FIND_ITEM_BY_GEOMETRY = """
    SELECT id, geometry_id, marker_id, owner_ucid, owner_name, title, deleted_at
      FROM bgb_items
     WHERE server_name = %s AND geometry_id = %s
     FOR UPDATE
"""

INSERT_ITEM = """
    INSERT INTO bgb_items (server_name, mission_token, kind, marker_id, geometry_id,
                           owner_ucid, owner_name, title, parent_id)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
    RETURNING id
"""

#: The generated ring belonging to one intel report, if it still has one.
FIND_RING_BY_PARENT = """
    SELECT id, geometry_id, title
      FROM bgb_items
     WHERE parent_id = %s AND kind = 'ring' AND deleted_at IS NULL
     FOR UPDATE
"""

TOUCH_ITEM_CONTENT = """
    UPDATE bgb_items
       SET content_changed_at = timezone('utc'::text, now()), title = %s
     WHERE id = %s
"""

TOMBSTONE_ITEM = """
    UPDATE bgb_items
       SET deleted_at = timezone('utc'::text, now())
     WHERE id = %s AND deleted_at IS NULL
    RETURNING geometry_id
"""

#: The mission drawings the last import left on the map, with their data,
#: for plan_mission_sync to compare against the mission as it is now.
LIVE_DRAWINGS_WITH_DATA = """
    SELECT i.id, i.geometry_id, i.title, g.data
      FROM bgb_items i
      JOIN bg_geometry2 g ON g.id = i.geometry_id AND g.server_name = i.server_name
     WHERE i.server_name = %s AND i.kind = 'drawing' AND i.deleted_at IS NULL
"""

#: A drawing carried over to a new mission load: same row, new owner token.
RETOKEN_ITEM = """
    UPDATE bgb_items
       SET mission_token = %s
     WHERE id = %s
"""

#: A drawing moved or edited in the mission: same row, new content.
RETOKEN_AND_TOUCH_ITEM = """
    UPDATE bgb_items
       SET mission_token = %s, title = %s,
           content_changed_at = timezone('utc'::text, now())
     WHERE id = %s
"""

LIVE_DRAWING_IDS = """
    SELECT id, geometry_id
      FROM bgb_items
     WHERE server_name = %s AND kind = 'drawing' AND deleted_at IS NULL
"""

#: Every map record on this server that is NOT a live player report or a ring
#: belonging to one, with its data -- the candidates a new drawing may replace
#: when it is the same type, name and place (domain.duplicates_of).
REPLACEABLE_GEOMETRY = """
    SELECT g.id, g.data
      FROM bg_geometry2 g
     WHERE g.server_name = %s
       AND NOT EXISTS (
            SELECT 1 FROM bgb_items i
             WHERE i.server_name = g.server_name AND i.geometry_id = g.id
               AND i.kind IN ('intel', 'ring', 'webring') AND i.deleted_at IS NULL)
"""

#: Live player reports with their data, for spotting a re-placed duplicate.
LIVE_INTEL_GEOMETRY = """
    SELECT i.id, i.geometry_id, g.data
      FROM bgb_items i
      JOIN bg_geometry2 g ON g.id = i.geometry_id AND g.server_name = i.server_name
     WHERE i.server_name = %s AND i.kind = 'intel' AND i.deleted_at IS NULL
       AND i.id <> %s
"""

DELETE_GEOMETRY_IDS = """
    DELETE FROM bg_geometry2
     WHERE server_name = %s AND id = ANY(%s)
"""

TOMBSTONE_BY_GEOMETRY = """
    UPDATE bgb_items
       SET deleted_at = timezone('utc'::text, now())
     WHERE server_name = %s AND geometry_id = ANY(%s) AND deleted_at IS NULL
"""

#: Live player reports with their current map data, for re-checking rings.
LIVE_INTEL_WITH_DATA = """
    SELECT i.id, i.mission_token, i.owner_name, g.data
      FROM bgb_items i
      JOIN bg_geometry2 g ON g.id = i.geometry_id AND g.server_name = i.server_name
     WHERE i.server_name = %s AND i.kind = 'intel' AND i.deleted_at IS NULL
"""

#: Bridge records whose map row is gone -- deleted from the website, by hand
#: in the database, or by DCSBattleground itself. Until they are retired the
#: bridge keeps "updating" a row that no longer exists, so a ring never comes
#: back.
TOMBSTONE_ORPHANS = """
    UPDATE bgb_items i
       SET deleted_at = timezone('utc'::text, now())
     WHERE i.server_name = %s AND i.deleted_at IS NULL AND i.kind <> 'webring'
       AND NOT EXISTS (SELECT 1 FROM bg_geometry2 g
                        WHERE g.id = i.geometry_id AND g.server_name = i.server_name)
    RETURNING i.id
"""

#: Live rings whose player report has been retired: the circle would
#: otherwise stay on the map with nothing under it.
RINGS_OF_RETIRED_INTEL = """
    SELECT r.id, r.geometry_id
      FROM bgb_items r
      JOIN bgb_items p ON p.id = r.parent_id
     WHERE r.server_name = %s AND r.kind = 'ring' AND r.deleted_at IS NULL
       AND p.deleted_at IS NOT NULL
"""

LIVE_INTEL_IDS = """
    SELECT id, geometry_id
      FROM bgb_items
     WHERE server_name = %s AND kind = 'intel' AND deleted_at IS NULL
"""

#: Expiry runs on the last DCS-driven content change, so website-only edits
#: never extend an intel report's life.
EXPIRED_INTEL = """
    SELECT id, geometry_id, title
      FROM bgb_items
     WHERE server_name = %s AND kind = 'intel' AND deleted_at IS NULL
       AND content_changed_at < timezone('utc'::text, now()) - make_interval(hours => %s)
"""

# ------------------------------------------------------------- bg_geometry2
#
# The website's table. Writes here are always qualified by server_name as well
# as id, so a wrong or hostile ID cannot reach another server's map.

#: `time` is not cosmetic. DCSBattleground publishes a row to open maps only
#: when it falls inside a window measured from this column
#: (session.go: `extract(EPOCH FROM now() - time) < RadarRefreshRate * 3`), so a
#: change that does not bump it is written to the database and never broadcast.
INSERT_GEOMETRY = """
    INSERT INTO bg_geometry2 (id, server_name, data, "time")
    VALUES (%s, %s, %s, timezone('utc'::text, now()))
"""

SELECT_GEOMETRY_FOR_UPDATE = """
    SELECT data
      FROM bg_geometry2
     WHERE id = %s AND server_name = %s
     FOR UPDATE
"""

UPDATE_GEOMETRY = """
    UPDATE bg_geometry2
       SET data = %s, "time" = timezone('utc'::text, now())
     WHERE id = %s AND server_name = %s
"""

#: Only ever called with an ID the bridge created, having already confirmed it
#: in bgb_items for this server. That is what keeps website-created geometry,
#: imported drawings and unrelated recon records out of reach.
DELETE_GEOMETRY = """
    DELETE FROM bg_geometry2
     WHERE id = %s AND server_name = %s
"""

# --------------------------------------------------------------- audit

AUDIT = """
    INSERT INTO bgb_audit (server_name, action, geometry_id, marker_id,
                           actor_ucid, actor_name, detail)
    VALUES (%s, %s, %s, %s, %s, %s, %s)
"""


# --------------------------------------------------------------- website rings

#: Points placed on the Battleground website: on this server's map, not from
#: the mission, and not created by the bridge (nothing in bgb_items for them,
#: in any state).
WEBSITE_POINTS = """
    SELECT g.id, g.data
      FROM bg_geometry2 g
     WHERE g.server_name = %s
       AND g.data->'fields'->>'type' IN ('markpoint', 'recon')
       AND COALESCE(g.data->'author'->>'name', '') <> 'Mission'
       AND NOT EXISTS (SELECT 1 FROM bgb_items i
                        WHERE i.server_name = g.server_name AND i.geometry_id = g.id)
"""

#: Rings the bridge drew around website reports, with their current data.
LIVE_WEB_RINGS = """
    SELECT i.id, i.geometry_id, i.source_geometry_id, g.data
      FROM bgb_items i
      JOIN bg_geometry2 g ON g.id = i.geometry_id AND g.server_name = i.server_name
     WHERE i.server_name = %s AND i.kind = 'webring' AND i.deleted_at IS NULL
"""

#: Website rings somebody deleted on the website, by report and the report's
#: title at the time. Not redrawn until the report is renamed.
DECLINED_WEB_RINGS = """
    SELECT DISTINCT i.source_geometry_id, i.title
      FROM bgb_items i
     WHERE i.server_name = %s AND i.kind = 'webring' AND i.deleted_at IS NOT NULL
       AND i.declined
"""

#: Live website rings whose map row is gone: deleted on the website by hand.
#: Marked declined so they stay gone.
DECLINE_MISSING_WEB_RINGS = """
    UPDATE bgb_items i
       SET deleted_at = timezone('utc'::text, now()), declined = true
     WHERE i.server_name = %s AND i.kind = 'webring' AND i.deleted_at IS NULL
       AND NOT EXISTS (SELECT 1 FROM bg_geometry2 g
                        WHERE g.id = i.geometry_id AND g.server_name = i.server_name)
"""

INSERT_WEB_RING_ITEM = """
    INSERT INTO bgb_items (server_name, mission_token, kind, geometry_id,
                           owner_name, title, source_geometry_id)
    VALUES (%s, '', 'webring', %s, %s, %s, %s)
"""
