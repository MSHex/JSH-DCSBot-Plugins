"""
The checks behind /jsh doctor, as pure functions over plain data.

Each one is a mistake that has already cost JSH an evening, and that the bot
itself either does not report or reports somewhere unhelpful. See CLAUDE.md.
Nothing here imports DCSServerBot, discord or psycopg.
"""
import re
from dataclasses import dataclass
from typing import Iterable, Optional

OK, WARN, FAIL, SKIP = 'ok', 'warn', 'fail', 'skip'
ICONS = {OK: '✅', WARN: '⚠️', FAIL: '❌', SKIP: '➖'}


@dataclass(frozen=True)
class Finding:
    level: str
    area: str
    text: str

    def line(self) -> str:
        return f"{ICONS[self.level]} {self.text}"


# ------------------------------------------------------------ nodes.yaml
def instances_by_node(nodes_yaml: dict) -> dict[str, set[str]]:
    """{node: {instance, ...}} from nodes.yaml as loaded."""
    out: dict[str, set[str]] = {}
    for node, body in (nodes_yaml or {}).items():
        names = set(((body or {}).get('instances') or {}).keys())
        out[str(node)] = {str(n) for n in names}
    return out


#: Top-level keys of a plugin config that are not instances.
RESERVED = {'DEFAULT', 'commands', 'chat_commands'}


def config_sections(plugin: str, config: dict, nodes: dict[str, set[str]],
                    server_names: Iterable[str]) -> list[Finding]:
    """
    A plugin config keys its sections on the INSTANCE name from nodes.yaml --
    or on a node, with instances inside. A section named after a SERVER
    validates, matches nothing and silently does nothing.
    """
    found = []
    instances = set().union(*nodes.values()) if nodes else set()
    servers = set(server_names)
    for key, body in (config or {}).items():
        key = str(key)
        if key in RESERVED or key in instances:
            continue
        if key in nodes:
            for inner in (body or {}):
                inner = str(inner)
                if inner in RESERVED or inner in nodes[key]:
                    continue
                found.append(_bad_section(plugin, f"{key} → {inner}", inner, servers, nodes[key]))
            continue
        found.append(_bad_section(plugin, key, key, servers, instances))
    return found


def _bad_section(plugin: str, where: str, key: str, servers: set[str],
                 instances: set[str]) -> Finding:
    if key in servers:
        return Finding(FAIL, 'config',
                       f"`{plugin}.yaml`: section `{where}` is a SERVER name. Sections key on the "
                       f"instance name from nodes.yaml, so this one does nothing.")
    hint = f" Instances are: {', '.join(sorted(instances))}." if instances else ""
    return Finding(WARN, 'config',
                   f"`{plugin}.yaml`: section `{where}` matches no instance or node, so it "
                   f"does nothing.{hint}")


def validation(main_yaml: dict) -> Finding:
    mode = str((main_yaml or {}).get('validation', 'lazy')).lower()
    if mode == 'strict':
        return Finding(OK, 'config', "`validation: strict` -- a bad config stops at load.")
    return Finding(WARN, 'config',
                   f"`validation: {mode}` in main.yaml. Under it a misnamed section or key is "
                   f"only a log line; `strict` stops the plugin and says why.")


# ---------------------------------------------------------------- Foothold
_CONFIG = re.compile(r'^Foothold[ _]Config.*\.lua$', re.IGNORECASE)


def foothold_files(instance: str, names: Optional[Iterable[str]]) -> list[Finding]:
    """
    The external config must be `Foothold Config.lua`, with a SPACE. With an
    underscore Foothold quietly uses the copy inside the .miz instead.
    `names` is the Missions/Saves listing, or None if it is not readable here.
    """
    if names is None:
        return [Finding(SKIP, 'foothold', f"{instance}: Missions/Saves not readable from this node.")]
    configs = [n for n in names if _CONFIG.match(n)]
    out = []
    for n in configs:
        if n.lower().startswith('foothold_config'):
            out.append(Finding(FAIL, 'foothold',
                               f"{instance}: `{n}` has an UNDERSCORE. Foothold only loads "
                               f"`{n.replace('_', ' ', 1)}`, so the .miz copy is used instead."))
    if configs and not out:
        out.append(Finding(OK, 'foothold', f"{instance}: external config `{configs[0]}` is named right."))
    return out


_RANKING = re.compile(r'^\s*RankingSystem\s*=\s*(\w+)', re.MULTILINE)


def ranking_system(instance: str, text: Optional[str]) -> Optional[Finding]:
    """RankingSystem = false turns every rank gate off; jsh_ranks then changes nothing."""
    if text is None:
        return None
    m = _RANKING.search(_strip_lua_comments(text))
    if not m:
        return Finding(WARN, 'foothold', f"{instance}: no `RankingSystem =` line in the external config.")
    if m.group(1).lower() == 'true':
        return Finding(OK, 'foothold', f"{instance}: `RankingSystem = true`.")
    return Finding(FAIL, 'foothold',
                   f"{instance}: `RankingSystem = {m.group(1)}` -- every rank gate is off, so "
                   f"nothing jsh_ranks sends has any effect.")


def _strip_lua_comments(text: str) -> str:
    text = re.sub(r'--\[(=*)\[.*?\]\1\]', '', text, flags=re.DOTALL)
    return re.sub(r'--[^\n]*', '', text)


# ----------------------------------------------------------------- Discord
def role_order(bot_top: int, roles: dict[str, Optional[int]], what: str) -> list[Finding]:
    """
    The bot can only add or remove roles BELOW its own highest one. `roles`
    is {name: position}, position None for a role that does not exist.
    """
    out = []
    missing = sorted(n for n, p in roles.items() if p is None)
    above = sorted(n for n, p in roles.items() if p is not None and p >= bot_top)
    if missing:
        out.append(Finding(FAIL, 'discord', f"{what}: no such role: {', '.join(missing)}."))
    if above:
        out.append(Finding(FAIL, 'discord',
                           f"{what}: the bot's role is not above {', '.join(above)}, so it "
                           f"cannot give or take {'it' if len(above) == 1 else 'them'}."))
    if roles and not missing and not above:
        out.append(Finding(OK, 'discord', f"{what}: the bot can manage all {len(roles)} role(s)."))
    return out


def members_intent(enabled: bool) -> Finding:
    if enabled:
        return Finding(OK, 'discord', "Members intent is on.")
    return Finding(FAIL, 'discord',
                   "Members intent is OFF: role changes are not seen, so rank-up announcements "
                   "and officer roles do nothing.")


# ---------------------------------------------------------------- database
def database(reversed_sessions: int, stale_open: int, cq_requirements: list[str]) -> list[Finding]:
    out = []
    if reversed_sessions:
        out.append(Finding(FAIL, 'database',
                           f"{reversed_sessions} session(s) end before they start. Every "
                           f"`tsrange(hop_on, hop_off)` in the bot raises on them -- /pilot status "
                           f"and AwardAutomation break. `/statfix run` repairs them."))
    else:
        out.append(Finding(OK, 'database', "No reversed sessions."))
    if stale_open:
        out.append(Finding(WARN, 'database',
                           f"{stale_open} session(s) open for over a day. The bot will close them "
                           f"at the MISSION's end time, crediting hours nobody flew; jsh_statfix "
                           f"closes them properly."))
    for name in cq_requirements:
        out.append(Finding(WARN, 'database',
                           f"logbook qualification `{name}` has requirements set, so logbook also "
                           f"grants it from a lifetime landing count, alongside jsh_cq."))
    return out


# ---------------------------------------------------------- AwardAutomation
def award_selectors(config: dict) -> dict[str, list[str]]:
    """{where: [server or instance name, ...]} from awardautomation.yaml's
    DEFAULT: hardcore.servers (or .server) and each `scope: server` rule."""
    body = (config or {}).get('DEFAULT') or {}
    out: dict[str, list[str]] = {}

    def names(section: dict) -> list[str]:
        listed = [str(x).strip() for x in (section.get('servers') or []) if str(x).strip()]
        single = str(section.get('server') or '').strip()
        return listed or ([single] if single else [])

    hardcore = names(body.get('hardcore') or {})
    if hardcore:
        out['hardcore'] = hardcore
    for key, rule in (body.get('rules') or {}).items():
        rule = rule or {}
        if str(rule.get('scope') or '').lower() == 'server' and names(rule):
            out[f"rule `{key}`"] = names(rule)
    return out


def award_servers(selectors: dict[str, list[str]], servers: set[str], instances: dict[str, str],
                  remembered: dict[str, str], configured_instances: set[str]) -> list[Finding]:
    """Each name AwardAutomation is given must lead to a server. `instances`
    maps an instance to its server where the bot recorded one; `remembered`
    is what AwardAutomation saw it resolve to last."""
    out = []
    for where, names in selectors.items():
        for name in names:
            if name in servers or instances.get(name) or remembered.get(name):
                continue
            if name in configured_instances:
                out.append(Finding(WARN, 'awards',
                                   f"{where}: instance `{name}` has never been seen running, so its server "
                                   f"is unknown and it is skipped until it runs once. Using its server name "
                                   f"(servers.yaml) always works."))
            else:
                out.append(Finding(FAIL, 'awards',
                                   f"{where}: `{name}` is neither a server nor an instance. Nothing from it "
                                   f"counts. Use the server name from servers.yaml."))
    if not out and selectors:
        out.append(Finding(OK, 'awards', "Every AwardAutomation server name leads to a server."))
    return out


# --------------------------------------------------------------- jsh_tasking
#: Discord's epoch, for decoding a snowflake's time.
DISCORD_EPOCH_MS = 1420070400000


def occurrence_id(snowflake: int) -> bool:
    """A recurring event's OCCURRENCE id (the last number in an event link) is
    a bare timestamp: its 22 low bits are zero. A real event id never is."""
    return snowflake > 0 and snowflake & ((1 << 22) - 1) == 0


def tasking(config: dict, posts: dict[str, dict]) -> list[Finding]:
    """jsh_tasking.yaml's DEFAULT against each post's saved aircraft and
    taskings ({event: body})."""
    from datetime import datetime, timezone
    body = (config or {}).get('DEFAULT') or {}
    fixed = list(body.get('fixed_wing') or [])
    rotary = list(body.get('rotary_wing') or [])
    if not fixed and not rotary:
        fixed = list(body.get('modules') or [])
    aircraft, taskings = set(fixed) | set(rotary), set(body.get('taskings') or [])
    titles = {str(e.get('key')): str(e.get('title') or e.get('key')) for e in body.get('events') or []}
    out = []

    for ev in body.get('events') or []:
        eid = ev.get('discord_event')
        try:
            eid = int(eid)
        except (TypeError, ValueError):
            continue
        if occurrence_id(eid):
            when = datetime.fromtimestamp(((eid >> 22) + DISCORD_EPOCH_MS) / 1000, timezone.utc)
            out.append(Finding(FAIL, 'tasking',
                               f"{titles.get(str(ev.get('key')))}: discord_event {eid} is one occurrence "
                               f"({when:%a %d %b %H:%M}Z), not the event, so it is never found. Use the "
                               f"number in the middle of the event link."))

    for event, saved in posts.items():
        saved = saved or {}
        name = titles.get(event, event or 'the post')
        post_aircraft = list(saved.get('fixed_wing') or []) + list(saved.get('rotary_wing') or [])
        if not post_aircraft and 'fixed_wing' not in saved and 'rotary_wing' not in saved:
            post_aircraft = list(saved.get('modules') or [])
        stale = [a for a in post_aircraft if aircraft and a not in aircraft]
        if stale:
            out.append(Finding(WARN, 'tasking',
                               f"{name} offers {', '.join(f'`{a}`' for a in stale)}, no longer in "
                               f"fixed_wing/rotary_wing; capabilities miss them, so they're offered every "
                               f"tasking. `/tasking choose what: fixed_wing` (and rotary_wing) and Submit."))
        old = [t for t in saved.get('taskings') or [] if taskings and t not in taskings]
        if old:
            out.append(Finding(WARN, 'tasking',
                               f"{name} offers tasking(s) {', '.join(f'`{t}`' for t in old)}, no longer in "
                               f"`taskings`. `/tasking choose what: taskings` and Submit."))

    capabilities = body.get('capabilities') or {}
    unknown_aircraft = [a for a in capabilities if aircraft and a not in aircraft]
    if unknown_aircraft:
        out.append(Finding(WARN, 'tasking',
                           f"capabilities for {', '.join(f'`{a}`' for a in unknown_aircraft)}: not an aircraft "
                           f"in fixed_wing/rotary_wing, so the entry does nothing. Names must match exactly."))
    unknown_tasks = sorted({str(t) for able in capabilities.values() for t in able or []
                            if taskings and str(t).casefold() not in {x.casefold() for x in taskings}})
    if unknown_tasks:
        out.append(Finding(WARN, 'tasking',
                           f"capabilities name {', '.join(f'`{t}`' for t in unknown_tasks)}, not in "
                           f"`taskings`: no aircraft is ever offered them."))
    if not out and (body or posts):
        out.append(Finding(OK, 'tasking', "Tasking posts, aircraft, taskings and capabilities agree."))
    return out


# ----------------------------------------------------------------- summary
def summary(findings: list[Finding]) -> str:
    fails = sum(f.level == FAIL for f in findings)
    warns = sum(f.level == WARN for f in findings)
    if not fails and not warns:
        return "All clear."
    return f"{fails} problem(s), {warns} warning(s)."
