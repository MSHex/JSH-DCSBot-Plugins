"""
battlegroundbridge 1.12 mission sync, end to end: the real BridgeStore.replace_drawings
against a real PostgreSQL, through a psql-backed stand-in for the async pool.

    python3 -B tests/bgb_sync_e2e_check.py <DCSServerBot checkout>

Three imports: unchanged drawings keep their row ID, a moved one is updated
in place, one gone from the mission is removed, a new one is inserted.
"""
import asyncio, contextlib, json, re, subprocess, sys, types, importlib.util, pathlib
ROOT = pathlib.Path(__file__).resolve().parent.parent / 'plugins/battlegroundbridge'
pkg = types.ModuleType('bgb'); pkg.__path__ = [str(ROOT)]; sys.modules['bgb'] = pkg
store = importlib.import_module('bgb.store')
PSQL="/usr/lib/postgresql/16/bin/psql"; BOT=pathlib.Path(sys.argv[1])
DSN="host=/var/tmp/pgtest dbname=postgres user=postgres"; DB="host=/var/tmp/pgtest dbname=bgb_e2e user=postgres"
def run(sql, dsn=DB):
    r=subprocess.run([PSQL,dsn,"-X","-q","-tA","-v","ON_ERROR_STOP=1"],input=sql,capture_output=True,text=True)
    if r.returncode: raise RuntimeError(r.stderr+sql)
    return [l.split('|') for l in r.stdout.strip().splitlines() if l]
def lit(v):
    if v is None: return 'NULL'
    if isinstance(v,list): return "ARRAY["+",".join(map(str,v))+"]::int[]"
    if isinstance(v,(int,float)): return str(v)
    return "'"+str(v).replace("'","''")+"'"
class Cur:
    def __init__(s,rows,rc): s.rows, s.rowcount = rows, rc
    async def fetchall(s): return [tuple(int(x) if x.lstrip('-').isdigit() else x for x in r) for r in s.rows]
    async def fetchone(s): return (await s.fetchall() or [None])[0]
class Conn:
    async def execute(s, q, params=()):
        it=iter(params); q=re.sub(r'%s',lambda m: lit(next(it)),q).strip().rstrip(';')
        if re.match(r'(UPDATE|DELETE)',q) and 'RETURNING' not in q:
            n=run(f"WITH x AS ({q} RETURNING 1) SELECT count(*) FROM x;")[0][0]; return Cur([],int(n))
        rows=run(q+';'); return Cur(rows,len(rows))
    def transaction(s): return contextlib.nullcontext_async()
class NC:
    async def __aenter__(s): return None
    async def __aexit__(s,*a): return False
contextlib.nullcontext_async=lambda: NC()
class Pool:
    def connection(s):
        class C:
            async def __aenter__(_): return Conn()
            async def __aexit__(_,*a): return False
        return C()
run("DROP DATABASE IF EXISTS bgb_e2e; CREATE DATABASE bgb_e2e;", DSN)
for f in [BOT/'sql/tables.sql', BOT/'plugins/battleground2/db/tables.sql', ROOT/'db/tables.sql', ROOT/'db/update_v1.2.sql', ROOT/'db/update_v1.12.sql']: run(f.read_text())
run("INSERT INTO servers (server_name) VALUES ('NA');")
import logging
cls=[c for n,c in vars(store).items() if isinstance(c,type) and hasattr(c,'replace_drawings')][0]
st=cls.__new__(cls); st.pool=Pool()
st._locks={} 
if not hasattr(st,'lock') or True:
    import asyncio as a
    locks={}
    st.lock=lambda name: locks.setdefault(name,a.Lock())
def tb(name,text,lat,lon): return {'name':name,'primitiveType':'TextBox','text':text,'location':{'lat':lat,'lng':lon},'colorString':'0xff0000ff','fillColorString':'0x00000000'}
def ids(): return run("SELECT g.id, i.title, g.data::json->'fields'->>'posPoint' FROM bg_geometry2 g JOIN bgb_items i ON i.geometry_id=g.id AND i.deleted_at IS NULL ORDER BY g.id;")
async def main():
    L1={'Common':[tb('Egypt Oil Platforms','Egypt offshore Oil & Gas rigs',32.09,30.93), tb('FARP Alpha','FARP A',31,30), tb('Old','gone soon',30,30)]}
    s=await st.replace_drawings('NA','tok1',L1,[],'Mission'); print('1:',s.describe()); a=ids(); print(a)
    L2={'Common':[tb('Egypt Oil Platforms','Egypt offshore Oil & Gas rigs',32.09,30.93), tb('FARP Alpha','FARP A',31.2,30), tb('New','hello',29,29)]}
    s=await st.replace_drawings('NA','tok2',L2,[],'Mission'); print('2:',s.describe()); b=ids(); print(b)
    s=await st.replace_drawings('NA','tok3',L2,[],'Mission'); print('3:',s.describe()); c=ids(); print(c)
    rig=lambda rows:[r[0] for r in rows if r[1]=='Egypt Oil Platforms']
    farp=lambda rows:[r for r in rows if r[1]=='FARP Alpha']
    assert rig(a)==rig(b)==rig(c), 'rig id changed'
    assert farp(a)[0][0]==farp(b)[0][0] and farp(a)[0][2]!=farp(b)[0][2], 'farp not moved in place'
    assert not any(r[1]=='Old' for r in b), 'old not removed'
    assert b==c
    assert run("SELECT count(*) FROM bg_geometry2;")==[[str(len(c))]], 'stray rows'
    print('E2E OK')

    # 1.13: rings around reports placed on the website.
    RINGS = {'enabled': True, 'systems': {'SA-11': 51275.52}}
    web = lambda title, lat: json.dumps({'title': title, 'author': {'name': 'Toby'},
                                         'fields': {'type': 'markpoint', 'posPoint': [lat, 30.0]}})
    run(f"INSERT INTO bg_geometry2 (id, server_name, data) VALUES (20001, 'NA', {lit(web('SA-11', 32.0))}),"
        f" (20002, 'NA', {lit(web('Armor', 31.0))});")
    rings = lambda: run("SELECT i.source_geometry_id, g.data::json->'fields'->>'center' FROM bgb_items i "
                        "JOIN bg_geometry2 g ON g.id = i.geometry_id WHERE i.kind = 'webring' "
                        "AND i.deleted_at IS NULL ORDER BY 1;")
    assert await st.sync_web_rings('NA', RINGS) == (1, 0, 0), 'website SA-11 got no ring'
    first = rings(); assert first == [['20001', '[32.0, 30.0]']], first
    assert await st.sync_web_rings('NA', RINGS) == (0, 0, 0), 'a correct ring was rewritten'
    run(f"UPDATE bg_geometry2 SET data = {lit(web('SA-11', 33.0))} WHERE id = 20001;")
    assert await st.sync_web_rings('NA', RINGS) == (0, 1, 0), 'moved report did not move ring'
    assert rings() == [['20001', '[33.0, 30.0]']], rings()
    # someone deletes the ring on the website: it stays gone ...
    run("DELETE FROM bg_geometry2 WHERE id IN (SELECT geometry_id FROM bgb_items WHERE kind='webring' AND deleted_at IS NULL);")
    assert await st.sync_web_rings('NA', RINGS) == (0, 0, 0), 'deleted ring redrawn'
    # ... and a mission import's orphan sweep does not undo that
    await st.replace_drawings('NA', 'tok4', L2, [], 'Mission')
    assert await st.sync_web_rings('NA', RINGS) == (0, 0, 0), 'import un-declined the ring'
    # ... until the report is renamed
    run(f"UPDATE bg_geometry2 SET data = {lit(web('SA-11 confirmed', 33.0))} WHERE id = 20001;")
    assert await st.sync_web_rings('NA', RINGS) == (1, 0, 0), 'renamed report not ringed'
    # the report deleted on the website takes its ring with it
    run("DELETE FROM bg_geometry2 WHERE id = 20001;")
    assert await st.sync_web_rings('NA', RINGS) == (0, 0, 1), 'orphan ring left'
    assert rings() == []
    # the bridge never rings its own rows or mission drawings
    assert run("SELECT count(*) FROM bgb_items WHERE kind='webring' AND source_geometry_id <> 20001;") == [['0']]
    print('WEB RINGS OK')
asyncio.run(main())
run("DROP DATABASE bgb_e2e;", DSN)
