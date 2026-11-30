"""
battlegroundbridge 1.9's same-title replacement and ring resync SQL, on a real
PostgreSQL, against the bot's own battleground2 tables and the bridge's.

    python3 -I tests/bgb_replace_sql_check.py <dsn> <DCSServerBot checkout>

Builds a throwaway database and drops it afterwards.
"""
import importlib.util
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('bgsql', ROOT / 'plugins/battlegroundbridge/sql.py')
S = importlib.util.module_from_spec(spec)
spec.loader.exec_module(S)

DSN = sys.argv[1] if len(sys.argv) > 1 else "host=/var/tmp/pgtest dbname=postgres user=postgres"
BOT = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else None
DB = 'bgb_replace_check'
PSQL = "/usr/lib/postgresql/16/bin/psql"
results = []


def eq(label, got, want):
    results.append((label, got == want, f"got {got!r}, want {want!r}"))


def run(script, dsn):
    r = subprocess.run([PSQL, dsn, "-X", "-q", "-tA", "-v", "ON_ERROR_STOP=1"],
                       input=script, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr.strip())
    return [l.split('|') for l in r.stdout.strip().splitlines() if l]


def lit(v):
    if isinstance(v, list):
        if v and isinstance(v[0], int):
            return "ARRAY[" + ",".join(str(x) for x in v) + "]::int[]"
        return "ARRAY[" + ",".join("'" + str(x).replace("'", "''") + "'" for x in v) + "]::text[]"
    if isinstance(v, int):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def q(dsn, query, *params):
    it = iter(params)
    return run(re.sub(r'%s', lambda m: lit(next(it)), query) + ';', dsn)


if BOT is None:
    sys.exit("usage: bgb_replace_sql_check.py <dsn> <DCSServerBot checkout>")
run(f"DROP DATABASE IF EXISTS {DB}; CREATE DATABASE {DB};", DSN)
db = re.sub(r'dbname=\S+', f'dbname={DB}', DSN)
try:
    for f in [BOT / 'sql/tables.sql', BOT / 'plugins/battleground2/db/tables.sql',
              ROOT / 'plugins/battlegroundbridge/db/tables.sql',
              ROOT / 'plugins/battlegroundbridge/db/update_v1.2.sql',
              ROOT / 'plugins/battlegroundbridge/db/update_v1.12.sql']:
        run(f.read_text(), db)
    run("""
    INSERT INTO servers (server_name) VALUES ('NA'), ('Other');
    INSERT INTO bg_geometry2 (id, server_name, data) VALUES
      (1, 'NA', '{"title": "SA-11 Kirovsk"}'),            -- website copy, same name as a label
      (2, 'NA', '{"title": "SA-11 Kirovsk"}'),            -- orphan from an old import
      (3, 'NA', '{"title": "SA-11 Kirovsk", "fields": {"posPoint": [30.1, 31.2], "side": "red"}, "author": {"name": "Curse"}}'),  -- PLAYER intel
      (4, 'NA', '{"title": "SA-11 ring"}'),               -- that intel's ring
      (5, 'NA', '{"title": "Front line"}'),               -- unrelated website drawing
      (6, 'Other', '{"title": "SA-11 Kirovsk"}');         -- another server
    INSERT INTO bgb_items (server_name, mission_token, kind, geometry_id) VALUES
      ('NA', 't', 'drawing', 2);
    INSERT INTO bgb_items (id, server_name, mission_token, kind, geometry_id, marker_id, owner_name)
      VALUES (50, 'NA', 't', 'intel', 3, 7, 'Curse');
    INSERT INTO bgb_items (server_name, mission_token, kind, geometry_id, parent_id)
      VALUES ('NA', 't', 'ring', 4, 50);
    """, db)
    cands = sorted(int(r[0]) for r in q(db, S.REPLACEABLE_GEOMETRY, 'NA'))
    eq("replaceable: everything on the server except live player intel and its ring",
       cands, [1, 2, 5])
    q(db, S.DELETE_GEOMETRY_IDS, 'NA', [1, 2])
    dropped = [1, 2]
    eq("DELETE_GEOMETRY_IDS removes exactly those, on this server only",
       sorted(int(r[0]) for r in run("SELECT id FROM bg_geometry2;", db)), [3, 4, 5, 6])
    q(db, S.DELETE_GEOMETRY_IDS, 'Other', [3])
    eq("...and cannot reach another server's id",
       run("SELECT count(*) FROM bg_geometry2 WHERE id = 3;", db), [['1']])
    q(db, S.TOMBSTONE_BY_GEOMETRY, 'NA', dropped)
    eq("the dropped orphan's mapping is tombstoned",
       run("SELECT count(*) FROM bgb_items WHERE geometry_id = 2 AND deleted_at IS NOT NULL;", db), [['1']])
    eq("the intel's mapping is untouched",
       run("SELECT count(*) FROM bgb_items WHERE id = 50 AND deleted_at IS NULL;", db), [['1']])
    eq("other live intel, excluding the report just created",
       [r[:2] for r in q(db, S.LIVE_INTEL_GEOMETRY, 'NA', 999)], [['50', '3']])
    eq("...and the new report itself is excluded", q(db, S.LIVE_INTEL_GEOMETRY, 'NA', 50), [])
    rows = q(db, S.LIVE_INTEL_WITH_DATA, 'NA')
    eq("live intel comes back with its map data for the ring resync",
       [(r[0], r[1], r[2]) for r in rows], [('50', 't', 'Curse')])
    run("UPDATE bgb_items SET deleted_at = now() WHERE id = 50;", db)
    eq("a deleted report is not resynced", q(db, S.LIVE_INTEL_WITH_DATA, 'NA'), [])

    # 1.11: the live SA-11 case. Report 60 is on the map but its ring row was
    # deleted on the website; report 70 was deleted on the website but its
    # ring (geometry 12) still stands. bgb_items still calls all four live.
    run("""
    INSERT INTO bg_geometry2 (id, server_name, data) VALUES
      (10, 'NA', '{"title": "SA-11"}'), (12, 'NA', '{"title": "SA-11 Range"}');
    INSERT INTO bgb_items (id, server_name, mission_token, kind, geometry_id, parent_id) VALUES
      (60, 'NA', 't', 'intel', 10, NULL), (61, 'NA', 't', 'ring', 11, 60),
      (70, 'NA', 't', 'intel', 13, NULL), (71, 'NA', 't', 'ring', 12, 70);
    """, db)
    eq("only the bridge's own rows without a map row are retired",
       sorted(int(r[0]) for r in q(db, S.TOMBSTONE_ORPHANS, 'NA')), [61, 70])
    eq("...and never another server's",
       run("SELECT count(*) FROM bgb_items WHERE server_name = 'Other' AND deleted_at IS NOT NULL;", db), [['0']])
    eq("rings left over deleted reports are found (70's, and 50's from above)",
       sorted(r[1] for r in q(db, S.RINGS_OF_RETIRED_INTEL, 'NA')), ['12', '4'])
    eq("the report that is still on the map is resynced, so it gets a new ring",
       [r[0] for r in q(db, S.LIVE_INTEL_WITH_DATA, 'NA')], ['60'])

    # 1.12: mission sync reads the live drawings with their data, and keeps
    # a carried-over row under the new mission token.
    run("""
    INSERT INTO bg_geometry2 (id, server_name, data) VALUES (20, 'NA', '{"title": "Rig"}');
    INSERT INTO bgb_items (id, server_name, mission_token, kind, geometry_id, title) VALUES
      (80, 'NA', 'old', 'drawing', 20, 'Egypt Oil Platforms');
    """, db)
    rows = q(db, S.LIVE_DRAWINGS_WITH_DATA, 'NA')
    eq("live mission drawings come back with name and data",
       [r for r in rows if r[0] == '80'], [['80', '20', 'Egypt Oil Platforms', '{"title": "Rig"}']])
    q(db, S.RETOKEN_ITEM, 'new', 80)
    eq("a kept drawing moves to the new mission token, row unchanged",
       run("SELECT mission_token, content_changed_at IS NULL OR content_changed_at = created_at FROM bgb_items WHERE id = 80;", db),
       [['new', 't']])
    q(db, S.RETOKEN_AND_TOUCH_ITEM, 'newer', 'Rig 2', 80)
    eq("an updated drawing gets the new token, name and a content timestamp",
       run("SELECT mission_token, title, content_changed_at > created_at FROM bgb_items WHERE id = 80;", db),
       [['newer', 'Rig 2', 't']])
finally:
    run(f"DROP DATABASE IF EXISTS {DB};", DSN)

failed = [r for r in results if not r[1]]
for label, ok, detail in results:
    print(' ok   ' if ok else ' FAIL ', label, '' if ok else f'-- {detail}')
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
