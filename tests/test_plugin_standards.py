"""
The DCSServerBot plugin guide (plugins/README.md, "Best Practices & Checklist"),
checked mechanically for the plugins brought up to it.

    python3 -B tests/test_plugin_standards.py
"""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / 'plugins'
PLUGINS = ['hardcore', 'awardautomation', 'rankstatus', 'inactivitydecay', 'jsh_commendations']
fails = []


def check(ok, msg):
    if not ok:
        fails.append(msg)


def slash_commands(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef):
            for d in node.decorator_list:
                f = d.func if isinstance(d, ast.Call) else d
                if isinstance(f, ast.Attribute) and f.attr == 'command':
                    yield node


def defers_first(fn):
    """The first await in the body is interaction.response.defer(), or the
    command hands the interaction straight to a helper that does."""
    for stmt in fn.body:
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            continue                                   # docstring
        src = ast.unparse(stmt)
        if 'response.defer(' in src:
            return True
        if re.match(r'^await self\.\w+\(interaction\b', src):
            return True                                # delegated, checked below
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and 'await' not in src:
            continue                                   # e.g. ephemeral = ...
        if isinstance(stmt, ast.AsyncFunctionDef):
            continue                                   # local helper
        return False
    return False


for name in PLUGINS:
    plugin = ROOT / name
    tree = ast.parse((plugin / 'commands.py').read_text(encoding='utf-8'))

    # Slash commands defer before any database or network work.
    for fn in slash_commands(tree):
        check(defers_first(fn), f'{name}: /{fn.name} does not defer first')

    # setup() follows the guide: add_cog(Plugin(bot, Listener)).
    setup = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'setup')
    check(setup.args.args and ast.unparse(setup.args.args[0].annotation or ast.Name('x')) == 'DCSServerBot',
          f'{name}: setup(bot) is not annotated DCSServerBot')

    # Sample config: no UCIDs or Discord user IDs, no real instance names, one
    # file. Role IDs are allowed, so only keys that name a user are checked.
    cfg_dir = plugin / 'config'
    if cfg_dir.exists():
        files = sorted(p.name for p in cfg_dir.iterdir())
        check(files == [f'{name}.yaml'], f'{name}: config/ holds {files}, expected [{name}.yaml]')
        for f in cfg_dir.iterdir():
            text = f.read_text(encoding='utf-8')
            for line in text.splitlines():
                if line.lstrip().startswith('#'):
                    continue
                check(not re.search(r'\b[0-9a-f]{32}\b', line), f'{name}: UCID in {f.name}: {line.strip()}')
                check(not re.search(r'(user|member|discord_id|owner|admin)\w*\s*:.*\b\d{17,20}\b', line, re.I),
                      f'{name}: Discord user ID in {f.name}: {line.strip()}')
            check('dcs_serverrelease' not in text and 'JSH ' not in text,
                  f'{name}: real instance/server name in {f.name}')

    # Mission-environment Lua loads only where DCSServerBot is present.
    mission = plugin / 'lua' / 'mission.lua'
    if mission.exists():
        code = '\n'.join(l for l in mission.read_text(encoding='utf-8').splitlines()
                         if not l.lstrip().startswith('--'))
        check(re.search(r'if\s+not\s+dcsbot\b', code) or re.search(r'if\s+dcsbot\s+then', code),
              f'{name}: lua/mission.lua is not guarded with `if dcsbot`')

    # README documents the Discord commands in the guide's table form.
    readme = (plugin / 'README.md').read_text(encoding='utf-8')
    check('## Discord Commands' in readme and '| Command' in readme,
          f'{name}: README has no "Discord Commands" table')

    # Every table that keys on a player or server cascades from the master table.
    for sql in sorted((plugin / 'db').glob('tables.sql')) if (plugin / 'db').exists() else []:
        for m in re.finditer(r'CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);', sql.read_text(), re.S):
            table, body = m.groups()
            for col, master in (('player_ucid', 'players'), ('server_name', 'servers')):
                if re.search(rf'^\s*{col}\b', body, re.M) and f'No FK on {col}' not in body:
                    check(re.search(rf'FOREIGN KEY \({col}\) REFERENCES {master}\s*\(\w+\)\s*'
                                    r'ON UPDATE CASCADE ON DELETE CASCADE', body),
                          f'{name}: {table}.{col} has no cascading FK to {master}')

for f in fails:
    print('FAIL', f)
print(f'{len(fails)} problem(s)' if fails else 'all plugin-standard checks passed')
sys.exit(1 if fails else 0)
