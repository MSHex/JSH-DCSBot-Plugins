"""
A psycopg-shaped async pool that runs every statement through psql, for the
end-to-end checks. Nothing here needs psycopg, discord.py or the bot.

    pool = Pool(dsn)
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT ...", (a, b))          # tuple rows
        async with conn.cursor(row_factory=dict_row) as cur:    # dict rows
            await cur.execute(...)

Statements run one at a time in autocommit; transactions and row locks are
accepted and ignored, so these checks test SQL and logic, not concurrency.
"""
import datetime as dt
import json
import re
import subprocess

PSQL = '/usr/lib/postgresql/16/bin/psql'


def psql(dsn, sql):
    r = subprocess.run([PSQL, dsn, '-X', '-q', '-tA', '-v', 'ON_ERROR_STOP=1'],
                       input=sql, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr.strip())
    return r.stdout


def lit(v):
    if v is None:
        return 'NULL'
    if isinstance(v, bool):
        return 'TRUE' if v else 'FALSE'
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, dt.datetime):
        return f"'{v.isoformat(sep=' ')}'::timestamp"
    if isinstance(v, (list, tuple, set)):
        v = list(v)
        if not v:
            return "'{}'"
        return 'ARRAY[' + ','.join(lit(x) for x in v) + ']'
    if hasattr(v, 'obj'):                      # psycopg Json / Jsonb wrapper
        # As psycopg sends them: Json is `json`, which has no || with jsonb.
        cast = '::jsonb' if type(v).__name__ == 'Jsonb' else '::json'
        return lit(json.dumps(v.obj)) + cast
    return "'" + str(v).replace("'", "''") + "'"


def _ts(value):
    """psql's json output gives timestamps as ISO strings; psycopg gives datetimes."""
    if isinstance(value, str) and re.match(r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d', value):
        try:
            return dt.datetime.fromisoformat(value)
        except ValueError:
            return value
    return value


class Cursor:
    def __init__(self, dsn, dicts):
        self.dsn, self.dicts, self.rows, self.rowcount = dsn, dicts, [], 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, query, params=()):
        if isinstance(params, dict):           # %(name)s placeholders
            q = re.sub(r'%\((\w+)\)s', lambda m: lit(params[m.group(1)]), query)
        else:
            it = iter(params or ())
            q = re.sub(r'%s', lambda m: lit(next(it)), query)
        q = q.replace('%%', '%').strip().rstrip(';')
        if re.match(r'(?is)^\s*(SELECT|WITH)\b', q) or re.search(r'(?is)\bRETURNING\b', q):
            rows = json.loads(psql(self.dsn, f"WITH q AS ({q}) SELECT COALESCE(json_agg(q), '[]') FROM q;"))
            rows = [{k: _ts(v) for k, v in r.items()} for r in rows]
            self.rows = rows if self.dicts else [tuple(r.values()) for r in rows]
            self.rowcount = len(rows)
        elif re.match(r'(?is)^\s*(UPDATE|DELETE|INSERT)\b', q):
            self.rowcount = int(psql(self.dsn, f"WITH q AS ({q} RETURNING 1) SELECT count(*) FROM q;"))
            self.rows = []
        else:
            psql(self.dsn, q + ';')
            self.rows, self.rowcount = [], 0
        return self

    async def fetchone(self):
        return self.rows[0] if self.rows else None

    async def fetchall(self):
        return list(self.rows)


class _Tx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class Conn:
    def __init__(self, dsn):
        self.dsn = dsn

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def cursor(self, row_factory=None):
        return Cursor(self.dsn, row_factory is not None)

    async def execute(self, query, params=()):
        return await Cursor(self.dsn, False).execute(query, params)

    def transaction(self):
        return _Tx()


class Pool:
    def __init__(self, dsn):
        self.dsn = dsn

    def connection(self):
        return Conn(self.dsn)
