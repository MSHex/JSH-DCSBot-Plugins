import asyncio
import io
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, cast

import discord
from core import Group, Plugin, PluginRequiredError, get_translation, utils
from discord import app_commands
from discord.ext import commands, tasks
from psycopg.rows import dict_row
from services.bot import DCSServerBot

from . import announce, boosts
from .rules import (
    CycleAction,
    CycleState,
    QualificationSnapshot,
    air_force_cross_qualified,
    combat_readiness_action,
    completed_milestones,
    hardcore_milestone_action,
    hardcore_session_streak,
    kill_death_ratio,
    one_time_milestone_action,
    recurring_milestone_plan,
    scoped_rule_state_key,
)

_ = get_translation(__name__.split('.')[1])
RULE_KEY = "combat_readiness"
HARDCORE_RULE_KEYS = ("air_achievement",)
STAT_RULE_KEYS = (
    "air_force_cross",
    "airmans_medal",
    "aerial_achievement",
    "air_commendation",
    "combat_action",
)
RECURRING_STAT_RULE_KEYS = ("airmans_medal", "combat_action")
#: Rules that award again unless `repeat: false`; every other rule awards once
#: unless `repeat: true`.
REPEAT_BY_DEFAULT = ("airmans_medal", "air_commendation", "combat_action", "combat_readiness")
DEFAULT_AWARD_IDS = {
    RULE_KEY: 26,
    "air_force_cross": 12,
    "airmans_medal": 14,
    "aerial_achievement": 17,
    "air_achievement": 28,
    "air_commendation": 24,
    "combat_action": 18,
}
DEFAULT_AWARD_NAMES = {
    RULE_KEY: "Combat Readiness Medal",
    "air_force_cross": "Air Force Cross",
    "airmans_medal": "Airman's Medal",
    "aerial_achievement": "Aerial Achievement Medal",
    "air_achievement": "Air Achievement Medal",
    "air_commendation": "Air Commendation Medal",
    "combat_action": "Combat Action Medal",
}
DEFAULT_STAT_RULES = {
    "air_commendation": {
        "enabled": True,
        "award_id": 24,
        "award_name": "Air Commendation Medal",
        "credits": 1500,
        "rescues_per_award": 100,
    },
    "air_force_cross": {
        "enabled": True,
        "award_id": 12,
        "award_name": "Air Force Cross",
        "credits": 4500,
        "minimum_flight_hours": 1000,
        "kd_ratio_over": 50.0,
    },
    "airmans_medal": {
        "enabled": True,
        "award_id": 14,
        "award_name": "Airman's Medal",
        "credits": 2500,
        "hours_per_award": 150,
        "aircraft_types": ["C-130J-30", "Hercules", "CH-47Fbl1", "UH-1H", "Mi-8MT"],
    },
    "aerial_achievement": {
        "enabled": True,
        "award_id": 17,
        "award_name": "Aerial Achievement Medal",
        "credits": 1500,
        "air_kills": 50,
    },
    "combat_action": {
        "enabled": True,
        "award_id": 18,
        "award_name": "Combat Action Medal",
        "credits": 750,
        "hours_per_award": 500,
    },
}


@dataclass(frozen=True)
class ProcessResult:
    action: CycleAction
    ucid: str
    cycle_number: int
    snapshot: QualificationSnapshot
    award_name: str | None = None
    credited_amount: int = 0
    campaign_name: str | None = None
    detail: str | None = None
    rule_key: str = RULE_KEY
    reason: str | None = None


@dataclass(frozen=True)
class CampaignMetrics:
    flight_seconds: int = 0
    cargo_seconds: int = 0
    kills: int = 0
    deaths: int = 0
    air_kills: int = 0
    #: Pilots rescued plus enemy pilots captured, from jsh_csar.
    rescues: int = 0

    @property
    def flight_hours(self) -> float:
        return self.flight_seconds / 3600.0

    @property
    def cargo_hours(self) -> float:
        return self.cargo_seconds / 3600.0

    @property
    def kd_ratio(self) -> float:
        return kill_death_ratio(self.kills, self.deaths)


class AwardAutomation(Plugin):
    awardautomation = Group(
        name="awardautomation",
        description=_("Manage automatic pilot awards")
    )

    def __init__(self, bot: DCSServerBot):
        super().__init__(bot)
        self._scan_lock = asyncio.Lock()
        self._hardcore_error_logged = False
        self._selector_warned: set[str] = set()
        self._tasks: set[asyncio.Task] = set()

    async def cog_load(self) -> None:
        await super().cog_load()
        await self._validate_configuration()
        if self.get_config().get('enabled', True):
            interval = max(1, int(self.get_config().get('scan_interval_minutes', 1)))
            self.reconcile.change_interval(minutes=interval)
            utils.safe_start(self.reconcile)
            if self.announce_channel_id():
                utils.safe_start(self.announcer)
            if self.boost_cfg().get('enabled') and self.boost_cfg().get('channel'):
                utils.safe_start(self.boost_loop)

    async def cog_unload(self) -> None:
        await utils.safe_cancel(self.reconcile)
        await utils.safe_cancel(self.announcer)
        await utils.safe_cancel(self.boost_loop)
        await super().cog_unload()

    # ------------------------------------------------------------ announcements
    def announce_cfg(self) -> dict:
        return self.get_config().get('announce') or {}

    def announce_channel_id(self) -> int | None:
        """`announce.channel`, else the older `notify_channel`."""
        value = self.announce_cfg().get('channel') or self.get_config().get('notify_channel')
        return int(value) if value else None

    @tasks.loop(minutes=1)
    async def announcer(self):
        try:
            await self.announce_new()
        except Exception:
            self.log.exception("AwardAutomation announcements failed; retrying in a minute.")

    @announcer.before_loop
    async def before_announcer(self):
        await self.bot.wait_until_ready()

    async def announce_new(self, now: datetime | None = None) -> int:
        """
        Post a congratulation card for every Logbook award and qualification
        not announced yet, whoever gave it. Each row is claimed in
        awardautomation_announced before it is posted, so it goes out once.
        On the first run, and for anything older than `lookback_hours`, rows
        are recorded without a post.
        """
        try:
            async with self._scan_lock:
                await self.pay_manual()
        except Exception:
            self.log.exception("AwardAutomation could not pay manually granted awards.")
        channel_id = self.announce_channel_id()
        channel = self.bot.get_channel(channel_id) if channel_id else None
        if not channel or not hasattr(channel, 'send'):
            if channel_id:
                self.log.warning("AwardAutomation announcement channel %s was not found.", channel_id)
            return 0
        cfg = self.announce_cfg()
        now = now or datetime.now(timezone.utc)
        lookback = float(cfg.get('lookback_hours', 72))
        posted = 0
        kinds = [k for k, on in (('award', cfg.get('awards', True)), ('qualification', cfg.get('qualifications', True)))
                 if on]
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                ping_off = await self._ping_off(cursor)
                for kind in kinds:
                    await self._baseline(cursor, kind)
                    for row in await self._unannounced(cursor, kind):
                        await cursor.execute("""
                            INSERT INTO awardautomation_announced (kind, player_ucid, item_id, granted_at)
                            VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING kind
                        """, (kind, row['player_ucid'], row['item_id'], row['granted_at']))
                        if not await cursor.fetchone():
                            continue                     # someone else got it
                        if announce.too_old(row['granted_at'], now, lookback):
                            continue
                        try:
                            await self._post_card(channel, kind, row, ping_off)
                            posted += 1
                        except (discord.Forbidden, discord.HTTPException) as ex:
                            self.log.warning("AwardAutomation could not announce %s for %s: %s",
                                             row['name'], row['player_ucid'], ex)
        return posted

    @staticmethod
    async def _ping_off(cursor) -> set[int]:
        """Pilots who switched rank-up pings off with jsh_ranks' /rankup-ping off."""
        await cursor.execute("SELECT to_regclass('jsh_ranks_ping_off') IS NOT NULL AS present")
        if not (await cursor.fetchone())['present']:
            return set()
        await cursor.execute("SELECT discord_id FROM jsh_ranks_ping_off")
        return {int(r['discord_id']) for r in await cursor.fetchall()}

    @staticmethod
    async def _baseline(cursor, kind: str) -> None:
        """First run for this kind: everything already in the Logbook is old news."""
        await cursor.execute("""
            INSERT INTO awardautomation_announce_started (kind) VALUES (%s)
            ON CONFLICT DO NOTHING RETURNING kind
        """, (kind,))
        if not await cursor.fetchone():
            return
        table, item = (('logbook_pilot_awards', 'award_id') if kind == 'award'
                       else ('logbook_pilot_qualifications', 'qualification_id'))
        await cursor.execute(f"""
            INSERT INTO awardautomation_announced (kind, player_ucid, item_id, granted_at, posted)
            SELECT %s, player_ucid, {item}, granted_at, FALSE FROM {table}
            ON CONFLICT DO NOTHING
        """, (kind,))

    @staticmethod
    async def _unannounced(cursor, kind: str) -> list[dict]:
        if kind == 'award':
            await cursor.execute("""
                SELECT pa.player_ucid, pa.award_id AS item_id, pa.granted_at, pa.citation,
                       a.name, a.image_url, a.ribbon_colors, g.name AS granted_by_name,
                       l.credited_amount, p.name AS pilot_name,
                       (SELECT COUNT(*) FROM logbook_pilot_awards o
                         WHERE o.player_ucid = pa.player_ucid AND o.award_id = pa.award_id
                           AND o.granted_at <= pa.granted_at) AS repeat
                FROM logbook_pilot_awards pa
                JOIN logbook_awards a ON a.id = pa.award_id
                LEFT JOIN players p ON p.ucid = pa.player_ucid
                LEFT JOIN players g ON g.ucid = pa.granted_by
                LEFT JOIN awardautomation_ledger l
                       ON l.player_ucid = pa.player_ucid AND l.award_id = pa.award_id
                      AND l.award_granted_at = pa.granted_at
                WHERE NOT EXISTS (SELECT 1 FROM awardautomation_announced x
                                  WHERE x.kind = 'award' AND x.player_ucid = pa.player_ucid
                                    AND x.item_id = pa.award_id AND x.granted_at = pa.granted_at)
                ORDER BY pa.granted_at LIMIT 25
            """)
        else:
            await cursor.execute("""
                SELECT pq.player_ucid, pq.qualification_id AS item_id, pq.granted_at, pq.expires_at,
                       q.name, q.description, q.aircraft_type, g.name AS granted_by_name, p.name AS pilot_name,
                       EXISTS (SELECT 1 FROM awardautomation_announced r
                               WHERE r.kind = 'qualification' AND r.player_ucid = pq.player_ucid
                                 AND r.item_id = pq.qualification_id AND r.granted_at < pq.granted_at) AS renewed
                FROM logbook_pilot_qualifications pq
                JOIN logbook_qualifications q ON q.id = pq.qualification_id
                LEFT JOIN players p ON p.ucid = pq.player_ucid
                LEFT JOIN players g ON g.ucid = pq.granted_by
                WHERE NOT EXISTS (SELECT 1 FROM awardautomation_announced x
                                  WHERE x.kind = 'qualification' AND x.player_ucid = pq.player_ucid
                                    AND x.item_id = pq.qualification_id AND x.granted_at = pq.granted_at)
                ORDER BY pq.granted_at LIMIT 25
            """)
        return await cursor.fetchall()

    async def _post_card(self, channel, kind: str, row: dict, ping_off: set[int]) -> None:
        member = await self.bot.get_member_by_ucid(row['player_ucid'])
        pilot = member.display_name if member else (row.get('pilot_name') or row['player_ucid'])
        quiet = not member or member.id in ping_off
        hint = bool(member) and 'jsh_ranks' in getattr(self.bot, 'plugins', {})
        if kind == 'award':
            colors = row.get('ribbon_colors')
            if isinstance(colors, str):
                try:
                    colors = json.loads(colors)
                except (TypeError, ValueError):
                    colors = None
            card = announce.award_card(
                pilot=pilot, mention=member.mention if member else None, award=row['name'],
                citation=row.get('citation'), credits=row.get('credited_amount'),
                granted_by=row.get('granted_by_name'), image_url=row.get('image_url'),
                ribbon_colors=colors, repeat=int(row.get('repeat') or 1), ping_hint=hint)
        else:
            card = announce.qualification_card(
                pilot=pilot, mention=member.mention if member else None, qualification=row['name'],
                expires_at=row.get('expires_at'), granted_by=row.get('granted_by_name'),
                description=row.get('description'), aircraft=row.get('aircraft_type'),
                renewed=bool(row.get('renewed')), ping_hint=hint)
        embed = discord.Embed(title=card.title, description=card.description, color=discord.Color.gold())
        if member:
            embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)
        for name, value in card.fields:
            embed.add_field(name=name, value=value, inline=True)
        if card.thumbnail:
            embed.set_thumbnail(url=card.thumbnail)
        if card.footer:
            embed.set_footer(text=card.footer)
        file = None
        if card.ribbon:
            ribbon = await asyncio.to_thread(self._ribbon, *card.ribbon)
            if ribbon:
                file = discord.File(io.BytesIO(ribbon), filename='ribbon.png')
                embed.set_image(url='attachment://ribbon.png')
        # Only the pilot may be pinged, and not if they switched pings off.
        allowed = discord.AllowedMentions(users=[member] if member and not quiet else [], roles=False,
                                          everyone=False)
        kwargs = dict(content=None if quiet else member.mention, embed=embed, allowed_mentions=allowed)
        if file:
            kwargs['file'] = file
        await channel.send(**kwargs)

    @staticmethod
    def _ribbon(name: str, colors: list) -> bytes | None:
        """The award's ribbon, drawn by the Logbook as on /pilot status."""
        try:
            from plugins.logbook.utils.ribbon import create_ribbon_rack, HAS_IMAGING
        except ImportError:
            return None
        if not HAS_IMAGING:
            return None
        return create_ribbon_rack([(name, colors, 1)], ribbons_per_row=1, scale=2.0)

    @staticmethod
    def repeats(rule_key: str, rule: dict[str, Any]) -> bool:
        """
        The rule's `repeat`: true awards the medal again at every further
        milestone, false awards it once per pilot. Unset keeps each rule's
        long-standing behaviour.
        """
        if 'repeat' in (rule or {}):
            return bool(rule['repeat'])
        return rule_key in REPEAT_BY_DEFAULT

    def combat_config(self) -> dict[str, Any]:
        return self.get_config().get('rules', {}).get(RULE_KEY, {})

    def campaign_id(self) -> int:
        return int(self.get_config().get('campaign_id', 1))

    def hardcore_server_selector(self) -> str:
        config = self.get_config()
        selector = str(config.get('hardcore', {}).get('server') or '').strip()
        if selector:
            return selector

        # Compatibility with <= 1.5 configurations.
        rules = config.get('rules', {})
        for key in (*HARDCORE_RULE_KEYS, RULE_KEY):
            selector = str(rules.get(key, {}).get('server') or '').strip()
            if selector:
                return selector
        return 'DCS.dcs_serverrelease'

    def hardcore_server_selectors(self) -> list[str]:
        """Every server or instance whose Hardcore sessions count: `hardcore.servers`
        (a list), else the single `hardcore.server`."""
        configured = self.get_config().get('hardcore', {}).get('servers') or []
        selectors = [str(s).strip() for s in configured if str(s).strip()]
        return selectors or [self.hardcore_server_selector()]

    async def _resolve_hardcore_servers(self, cursor) -> list[str]:
        """Every listed server that resolves. One that does not is skipped,
        with a warning, so the others keep counting; only none at all fails."""
        names: list[str] = []
        problems: list[str] = []
        for selector in self.hardcore_server_selectors():
            try:
                name = await self._resolve_campaign_server(cursor, selector, 'hardcore')
            except RuntimeError as ex:
                problems.append(str(ex))
                continue
            if name not in names:
                names.append(name)
        if not names:
            raise RuntimeError('; '.join(problems))
        for problem in problems:
            if problem not in self._selector_warned:
                self._selector_warned.add(problem)
                self.log.warning("AwardAutomation Hardcore: %s Skipped; the other server(s) still count.", problem)
        return names

    def hardcore_rules(self) -> list[tuple[str, dict[str, Any]]]:
        rules = self.get_config().get('rules', {})
        return [
            (key, rules[key])
            for key in HARDCORE_RULE_KEYS
            if key in rules and rules[key].get('enabled', True)
        ]

    def stat_rules(self) -> list[tuple[str, dict[str, Any]]]:
        rules = self.get_config().get('rules', {})
        configured = []
        for key in STAT_RULE_KEYS:
            rule = dict(DEFAULT_STAT_RULES[key])
            rule.update(rules.get(key, {}))
            # Missing scope preserves the <= 1.5 campaign-wide behavior.
            rule.setdefault('scope', 'campaign')
            if rule.get('enabled', True):
                configured.append((key, rule))
        return configured

    @staticmethod
    def _stat_scope(rule: dict[str, Any]) -> str:
        return str(rule.get('scope', 'campaign')).strip().casefold()

    @staticmethod
    def _rule_server_selectors(rule: dict[str, Any]) -> list[str]:
        """A rule's `servers` list, else its single `server`."""
        listed = [str(s).strip() for s in (rule.get('servers') or []) if str(s).strip()]
        if listed:
            return listed
        single = str(rule.get('server') or '').strip()
        return [single] if single else []

    @staticmethod
    def _scope_cache_key(rule: dict[str, Any]) -> str:
        scope = AwardAutomation._stat_scope(rule)
        if scope == 'campaign':
            return 'campaign'
        return 'server:' + '|'.join(AwardAutomation._rule_server_selectors(rule))

    def hardcore_available(self) -> bool:
        return bool(self.bot.cogs.get('Hardcore') and self.hardcore_rules())

    def _qualification_ids(self) -> tuple[set[int], set[int]]:
        qualifications = self.combat_config().get('qualifications', {})
        return (
            {int(value) for value in qualifications.get('aar_ids', [])},
            {int(value) for value in qualifications.get('ifr_ids', [])},
        )

    async def _award_for_rule(
        self,
        cursor,
        rule_key: str,
        rule: dict[str, Any],
        *,
        lock: bool = False,
    ):
        """Resolve an award by stable ID, with a name-only compatibility fallback."""
        suffix = " FOR SHARE" if lock else ""
        award_id = rule.get('award_id', DEFAULT_AWARD_IDS.get(rule_key))
        if award_id is not None:
            await cursor.execute(
                f"SELECT id, name FROM logbook_awards WHERE id = %s{suffix}",
                (int(award_id),),
            )
            return await cursor.fetchone()

        # Compatibility with AwardAutomation <= 1.3 external configurations.
        award_name = str(rule.get('award') or '').strip()
        if not award_name:
            return None
        await cursor.execute(
            f"SELECT id, name FROM logbook_awards WHERE LOWER(name) = LOWER(%s){suffix}",
            (award_name,),
        )
        return await cursor.fetchone()

    @staticmethod
    def _award_label(rule_key: str, rule: dict[str, Any]) -> str:
        return str(
            rule.get('award_name')
            or DEFAULT_AWARD_NAMES.get(rule_key)
            or rule.get('award')
            or f"Award ID {rule.get('award_id', '?')}"
        )

    async def _resolve_server_name(self, cursor, selector: str | None) -> tuple[str, str] | None:
        """Resolve an exact registered server name or exact DCS instance name."""
        if not selector:
            return None

        await cursor.execute(
            "SELECT server_name FROM servers WHERE server_name = %s",
            (selector,),
        )
        server = await cursor.fetchone()
        if server:
            return server['server_name'], 'server'

        await cursor.execute("""
            SELECT DISTINCT server_name
            FROM instances
            WHERE instance = %s AND server_name IS NOT NULL
            ORDER BY server_name
        """, (selector,))
        servers = await cursor.fetchall()
        if len(servers) > 1:
            names = ', '.join(row['server_name'] for row in servers)
            raise RuntimeError(
                f"Instance selector '{selector}' maps to multiple servers ({names}); "
                "configure an exact server name instead."
            )
        if servers:
            await self._remember(cursor, selector, servers[0]['server_name'])
            return servers[0]['server_name'], 'instance'

        # Not in the instances table (an agent node's instance can be missing
        # there): ask the running bot, which knows every node's instances
        # straight from nodes.yaml.
        live = {
            server.name
            for server in self.bot.servers.values()
            if getattr(getattr(server, 'instance', None), 'name', None) == selector
        }
        if len(live) > 1:
            raise RuntimeError(
                f"Instance selector '{selector}' maps to multiple servers "
                f"({', '.join(sorted(live))}); configure an exact server name instead."
            )
        if live:
            name = live.pop()
            await self._remember(cursor, selector, name)
            return name, 'instance'

        # Not running right now (a stopped server on an agent node is in
        # neither place): the last server this name resolved to.
        await cursor.execute(
            "SELECT server_name FROM awardautomation_selectors WHERE selector = %s", (selector,))
        remembered = await cursor.fetchone()
        if remembered:
            return remembered['server_name'], 'remembered'
        return None

    @staticmethod
    async def _remember(cursor, selector: str, server_name: str) -> None:
        await cursor.execute("""
            INSERT INTO awardautomation_selectors (selector, server_name) VALUES (%s, %s)
            ON CONFLICT (selector) DO UPDATE
            SET server_name = excluded.server_name, resolved_at = NOW() AT TIME ZONE 'utc'
        """, (selector, server_name))

    async def _validate_configuration(self) -> None:
        config = self.get_config()
        if not config.get('enabled', True):
            self.log.info("AwardAutomation is disabled by configuration.")
            return

        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute(
                    "SELECT id, name, start, stop FROM campaigns WHERE id = %s",
                    (self.campaign_id(),),
                )
                campaign = await cursor.fetchone()
                if not campaign:
                    self.log.error(
                        "AwardAutomation campaign_id %s does not exist.", self.campaign_id()
                    )
                elif not await self._active_campaign(cursor):
                    self.log.warning(
                        "AwardAutomation campaign ID %s ('%s') is not active; awards will be "
                        "held until it becomes active.",
                        campaign['id'], campaign['name'],
                    )

                rules_to_validate = []
                combat_rule = self.combat_config()
                if combat_rule.get('enabled', True):
                    rules_to_validate.append((RULE_KEY, combat_rule))
                rules_to_validate.extend(self.hardcore_rules())
                rules_to_validate.extend(self.stat_rules())

                configured_rules = config.get('rules', {})
                missing_stat_rules = [
                    key for key in STAT_RULE_KEYS if key not in configured_rules
                ]
                if missing_stat_rules:
                    self.log.warning(
                        "AwardAutomation external configuration is missing statistical rules %s; "
                        "built-in campaign-scoped defaults will be used.",
                        ', '.join(missing_stat_rules),
                    )

                for rule_key, rule in rules_to_validate:
                    award = await self._award_for_rule(cursor, rule_key, rule)
                    if not award:
                        award_id = rule.get('award_id', DEFAULT_AWARD_IDS.get(rule_key))
                        if award_id is not None:
                            self.log.error(
                                "AwardAutomation rule '%s' references missing Logbook award ID %s.",
                                rule_key, award_id
                            )
                        else:
                            self.log.error(
                                "AwardAutomation rule '%s' references missing Logbook award '%s'.",
                                rule_key, rule.get('award')
                            )
                    else:
                        expected_name = str(
                            rule.get('award_name')
                            or DEFAULT_AWARD_NAMES.get(rule_key)
                            or ''
                        ).strip()
                        if expected_name and award['name'].casefold() != expected_name.casefold():
                            self.log.warning(
                                "AwardAutomation rule '%s' uses award ID %s, which Logbook names "
                                "'%s' (configured label: '%s'). The ID is authoritative.",
                                rule_key, award['id'], award['name'], expected_name
                            )
                        if rule.get('award_id') is None:
                            self.log.warning(
                                "AwardAutomation rule '%s' has no award_id; using built-in ID %s. "
                                "Add that award_id to the external configuration.",
                                rule_key, award['id']
                            )

                    if rule_key in STAT_RULE_KEYS:
                        scope = self._stat_scope(rule)
                        if scope not in {'campaign', 'server'}:
                            self.log.error(
                                "AwardAutomation rule '%s' has invalid scope '%s'; use "
                                "'campaign' or 'server'.",
                                rule_key, scope,
                            )
                        elif scope == 'server':
                            if not self._rule_server_selectors(rule):
                                self.log.error(
                                    "AwardAutomation server-scoped rule '%s' requires server or servers.",
                                    rule_key,
                                )
                            else:
                                try:
                                    resolved = await self._stat_scope_server(cursor, rule_key, rule)
                                    self.log.info(
                                        "AwardAutomation rule '%s' is limited to server(s) %s.",
                                        rule_key, ', '.join(resolved),
                                    )
                                except RuntimeError as ex:
                                    self.log.error("AwardAutomation rule '%s': %s", rule_key, ex)

                    if rule_key == 'air_commendation' and not await self._csar_installed(cursor):
                        self.log.warning(
                            "AwardAutomation rule 'air_commendation' counts jsh_csar rescues, "
                            "but jsh_csar is not installed; nobody will reach it."
                        )

                    if rule_key == 'airmans_medal' and not rule.get('aircraft_types'):
                        self.log.error(
                            "AwardAutomation rule 'airmans_medal' requires at least one exact "
                            "statistics.slot value in aircraft_types."
                        )

                if self.hardcore_rules():
                    try:
                        resolved_names = await self._resolve_hardcore_servers(cursor)
                        self.log.info(
                            "AwardAutomation Hardcore medals use server(s) %s in campaign ID %s.",
                            ', '.join(resolved_names), self.campaign_id(),
                        )
                    except RuntimeError as ex:
                        self.log.error("AwardAutomation Hardcore configuration: %s", ex)

                if combat_rule.get('enabled', True):
                    aar_ids, ifr_ids = self._qualification_ids()
                    if not aar_ids or not ifr_ids:
                        self.log.error(
                            "Combat Readiness requires non-empty AAR and IFR qualification ID lists."
                        )
                    else:
                        await cursor.execute("SELECT id, name FROM logbook_qualifications ORDER BY id")
                        definitions = {int(row['id']): row['name'] for row in await cursor.fetchall()}
                        missing_aar = aar_ids - definitions.keys()
                        missing_ifr = ifr_ids - definitions.keys()
                        if missing_aar:
                            self.log.warning(
                                "Logbook AAR qualification IDs do not exist: %s.", sorted(missing_aar)
                            )
                        if missing_ifr:
                            self.log.warning(
                                "Logbook IFR qualification IDs do not exist: %s.", sorted(missing_ifr)
                            )

        if self.hardcore_rules() and not self.bot.cogs.get('Hardcore'):
            self.log.info(
                "Hardcore plugin is not loaded; Hardcore milestone awards are inactive. "
                "Combat Readiness remains available."
            )

    async def _candidate_ucids(self) -> list[str]:
        ucids: set[str] = set()
        async with self.apool.connection() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute("""
                    SELECT player_ucid FROM logbook_pilot_qualifications
                    UNION
                    SELECT player_ucid FROM awardautomation_state
                    WHERE POSITION(':campaign:' IN rule_key) = 0
                    UNION
                    SELECT DISTINCT s.player_ucid
                    FROM statistics s
                    JOIN missions m ON m.id = s.mission_id
                    JOIN campaigns_servers cs ON cs.server_name = m.server_name
                    JOIN campaigns c ON c.id = cs.campaign_id
                    WHERE c.id = %s
                      AND (NOW() AT TIME ZONE 'utc')
                          BETWEEN c.start AND COALESCE(c.stop, NOW() AT TIME ZONE 'utc')
                      AND tsrange(
                            s.hop_on,
                            -- GREATEST: the bot's close_all_statistics can leave hop_off < hop_on,
                            -- and an inverted tsrange raises, which used to stop the whole scan.
                            GREATEST(s.hop_on, COALESCE(s.hop_off, NOW() AT TIME ZONE 'utc')),
                            '[)'
                          ) && tsrange(
                            c.start,
                            COALESCE(c.stop, NOW() AT TIME ZONE 'utc'),
                            '[)'
                          )
                """, (self.campaign_id(),))
                ucids.update(row[0] for row in await cursor.fetchall())

        if self.hardcore_available():
            try:
                async with self.apool.connection() as conn:
                    async with conn.cursor(row_factory=dict_row) as cursor:
                        server_names = await self._resolve_hardcore_servers(cursor)
                        await cursor.execute("""
                            SELECT DISTINCT player_ucid
                            FROM hardcore_sessions
                            WHERE settled = TRUE
                              AND campaign_id = %s
                              AND server_name = ANY(%s::TEXT[])
                        """, (self.campaign_id(), server_names))
                        ucids.update(row['player_ucid'] for row in await cursor.fetchall())
                self._hardcore_error_logged = False
            except Exception as ex:
                if not self._hardcore_error_logged:
                    self.log.error(
                        "Hardcore milestone scanning is unavailable: %s Combat Readiness will continue.", ex
                    )
                    self._hardcore_error_logged = True
        return sorted(ucids)

    async def _qualification_snapshot(self, cursor, ucid: str) -> QualificationSnapshot:
        await cursor.execute("""
            SELECT q.id, q.name,
                   (pq.expires_at IS NULL OR
                    pq.expires_at > (NOW() AT TIME ZONE 'utc')) AS is_valid
            FROM logbook_pilot_qualifications pq
            JOIN logbook_qualifications q ON q.id = pq.qualification_id
            WHERE pq.player_ucid = %s
            ORDER BY q.name
        """, (ucid,))
        rows = await cursor.fetchall()
        aar_ids, ifr_ids = self._qualification_ids()
        aar_names = tuple(
            row['name'] for row in rows
            if row['is_valid'] and int(row['id']) in aar_ids
        )
        ifr_names = tuple(
            row['name'] for row in rows
            if row['is_valid'] and int(row['id']) in ifr_ids
        )
        return QualificationSnapshot(
            aar_valid=bool(aar_names),
            ifr_valid=bool(ifr_names),
            aar_names=aar_names,
            ifr_names=ifr_names,
        )

    async def _active_campaign(self, cursor) -> dict | None:
        """Return the configured campaign only while it is active."""
        await cursor.execute("""
            SELECT id, name, start, stop
            FROM campaigns
            WHERE id = %s
              AND (NOW() AT TIME ZONE 'utc')
                  BETWEEN start AND COALESCE(stop, NOW() AT TIME ZONE 'utc')
        """, (self.campaign_id(),))
        return await cursor.fetchone()

    async def _server_in_campaign(self, cursor, server_name: str) -> bool:
        await cursor.execute("""
            SELECT 1
            FROM campaigns_servers
            WHERE campaign_id = %s AND server_name = %s
        """, (self.campaign_id(), server_name))
        return bool(await cursor.fetchone())

    async def _resolve_campaign_server(
        self,
        cursor,
        selector: str | None,
        rule_key: str,
    ) -> str:
        if not selector:
            raise RuntimeError(
                f"AwardAutomation rule '{rule_key}' requires a server selector."
            )
        resolved = await self._resolve_server_name(cursor, selector)
        if not resolved:
            raise RuntimeError(
                f"Server selector '{selector}' matches neither a registered server "
                "name nor a DCS instance name."
            )
        server_name, _ = resolved
        if not await self._server_in_campaign(cursor, server_name):
            raise RuntimeError(
                f"Server '{server_name}' is not assigned to campaign ID {self.campaign_id()}."
            )
        return server_name

    async def _stat_scope_server(
        self,
        cursor,
        rule_key: str,
        rule: dict[str, Any],
    ) -> list[str] | None:
        """The server names a server-scoped rule counts, or None for the whole campaign."""
        scope = self._stat_scope(rule)
        if scope == 'campaign':
            return None
        if scope != 'server':
            raise RuntimeError(
                f"AwardAutomation rule '{rule_key}' has unsupported scope '{scope}'."
            )
        selectors = self._rule_server_selectors(rule)
        if not selectors:
            raise RuntimeError(f"AwardAutomation rule '{rule_key}' requires server or servers.")
        names: list[str] = []
        for selector in selectors:
            name = await self._resolve_campaign_server(cursor, selector, rule_key)
            if name not in names:
                names.append(name)
        return names

    def _credit_cap(self) -> int | None:
        try:
            value = self.get_config(plugin_name='creditsystem').get('max_points')
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            self.log.warning("CreditSystem max_points is invalid; no cap will be applied.")
            return None

    async def _grant_award(
        self,
        cursor,
        ucid: str,
        rule_key: str,
        cycle_number: int,
        snapshot: QualificationSnapshot,
        rule: dict[str, Any],
        citation: str,
        reason: str,
        *,
        campaign: dict | None = None,
        state_after: CycleState = CycleState.AWARDED_LOCKED,
        cycle_after: int | None = None,
        state_rule_key: str | None = None,
    ) -> ProcessResult:
        state_key = state_rule_key or rule_key
        reward = max(0, int(rule.get('credits', 0)))

        award = await self._award_for_rule(cursor, rule_key, rule, lock=True)
        if not award:
            award_id = rule.get('award_id', DEFAULT_AWARD_IDS.get(rule_key))
            reference = (
                f"ID {award_id}"
                if award_id is not None
                else repr(rule.get('award'))
            )
            return ProcessResult(
                CycleAction.NONE, ucid, cycle_number, snapshot,
                detail=f"Logbook award {reference} was not found.",
                rule_key=rule_key,
            )

        if campaign is None:
            campaign = await self._active_campaign(cursor)
        if not campaign:
            return ProcessResult(
                CycleAction.NONE, ucid, cycle_number, snapshot,
                detail=(
                    f"Campaign ID {self.campaign_id()} does not exist or is not active; "
                    "the medal and credit reward were held."
                ),
                rule_key=rule_key,
            )

        await cursor.execute("""
            INSERT INTO awardautomation_ledger
                (player_ucid, rule_key, cycle_number, award_id, campaign_id,
                 configured_credit_reward, credited_amount, old_credits, new_credits)
            VALUES (%s, %s, %s, %s, %s, %s, 0, 0, 0)
            ON CONFLICT (player_ucid, rule_key, cycle_number) DO NOTHING
            RETURNING id
        """, (
            ucid, state_key, cycle_number, award['id'], campaign['id'], reward
        ))
        ledger = await cursor.fetchone()
        if not ledger:
            await cursor.execute("""
                UPDATE awardautomation_state
                SET state = %s,
                    cycle_number = %s,
                    updated_at = NOW() AT TIME ZONE 'utc'
                WHERE player_ucid = %s AND rule_key = %s
            """, (
                state_after.value,
                cycle_after if cycle_after is not None else cycle_number,
                ucid,
                state_key,
            ))
            return ProcessResult(
                CycleAction.NONE, ucid, cycle_number, snapshot,
                detail="This cycle already exists in the automation ledger.",
                rule_key=rule_key,
            )

        await cursor.execute("""
            INSERT INTO credits (campaign_id, player_ucid, points)
            VALUES (%s, %s, 0)
            ON CONFLICT (campaign_id, player_ucid) DO NOTHING
        """, (campaign['id'], ucid))
        await cursor.execute("""
            SELECT points FROM credits
            WHERE campaign_id = %s AND player_ucid = %s
            FOR UPDATE
        """, (campaign['id'], ucid))
        old_credits = int((await cursor.fetchone())['points'])
        cap = self._credit_cap()
        new_credits = old_credits + reward
        if cap is not None:
            new_credits = min(new_credits, cap)
        credited_amount = max(0, new_credits - old_credits)

        await cursor.execute("""
            UPDATE credits SET points = %s
            WHERE campaign_id = %s AND player_ucid = %s
        """, (new_credits, campaign['id'], ucid))
        await cursor.execute("""
            INSERT INTO credits_log
                (campaign_id, event, player_ucid, old_points, new_points, remark)
            VALUES (%s, 'award', %s, %s, %s, %s)
        """, (
            campaign['id'], ucid, old_credits, new_credits,
            f"Automatic reward: {award['name']} ({rule_key}, cycle {cycle_number})"
        ))
        await cursor.execute("""
            INSERT INTO logbook_pilot_awards
                (player_ucid, award_id, granted_by, granted_at, citation)
            VALUES (
                %s,
                %s,
                NULL,
                (NOW() AT TIME ZONE 'utc') +
                    (MOD(%s, 1000000) * INTERVAL '1 microsecond'),
                %s
            )
            RETURNING granted_at
        """, (
            ucid, award['id'], ledger['id'], citation
        ))
        award_granted_at = (await cursor.fetchone())['granted_at']
        # award_granted_at identifies the exact logbook row, so a later
        # /award revoke of it can be matched and its credits taken back.
        await cursor.execute("""
            UPDATE awardautomation_ledger
            SET credited_amount = %s, old_credits = %s, new_credits = %s,
                granted_at = NOW() AT TIME ZONE 'utc', award_granted_at = %s
            WHERE id = %s
        """, (credited_amount, old_credits, new_credits, award_granted_at, ledger['id']))
        await cursor.execute("""
            UPDATE awardautomation_state
            SET state = %s,
                cycle_number = %s,
                last_awarded_at = NOW() AT TIME ZONE 'utc',
                updated_at = NOW() AT TIME ZONE 'utc'
            WHERE player_ucid = %s AND rule_key = %s
        """, (
            state_after.value,
            cycle_after if cycle_after is not None else cycle_number,
            ucid,
            state_key,
        ))

        return ProcessResult(
            CycleAction.AWARD,
            ucid,
            cycle_number,
            snapshot,
            award_name=award['name'],
            credited_amount=credited_amount,
            campaign_name=campaign['name'],
            rule_key=rule_key,
            reason=reason,
        )

    async def _campaign_metrics(
        self,
        cursor,
        ucid: str,
        rule_key: str,
        rule: dict[str, Any],
        cargo_aircraft: list[str],
    ) -> tuple[dict | None, CampaignMetrics | None, str | None]:
        campaign = await self._active_campaign(cursor)
        if not campaign:
            return None, None, None

        scope_servers = await self._stat_scope_server(cursor, rule_key, rule)
        # One name for labels and the progress key. A single server keeps the
        # exact key it always had, so existing progress carries over.
        scope_server = ', '.join(scope_servers) if scope_servers else None

        normalized_aircraft = sorted({
            str(value).strip().casefold()
            for value in cargo_aircraft
            if str(value).strip()
        })
        await cursor.execute("""
            SELECT
                COALESCE(ROUND(SUM(GREATEST(0, EXTRACT(EPOCH FROM (
                    LEAST(
                        COALESCE(s.hop_off, NOW() AT TIME ZONE 'utc'),
                        COALESCE(c.stop, NOW() AT TIME ZONE 'utc')
                    ) - GREATEST(s.hop_on, c.start)
                ))))), 0)::BIGINT AS flight_seconds,
                COALESCE(ROUND(SUM(CASE
                    WHEN LOWER(s.slot) = ANY(%s::TEXT[]) THEN
                        GREATEST(0, EXTRACT(EPOCH FROM (
                            LEAST(
                                COALESCE(s.hop_off, NOW() AT TIME ZONE 'utc'),
                                COALESCE(c.stop, NOW() AT TIME ZONE 'utc')
                            ) - GREATEST(s.hop_on, c.start)
                        )))
                    ELSE 0
                END)), 0)::BIGINT AS cargo_seconds,
                COALESCE(SUM(s.kills), 0)::BIGINT AS kills,
                COALESCE(SUM(
                    COALESCE(s.deaths_planes, 0) +
                    COALESCE(s.deaths_helicopters, 0) +
                    COALESCE(s.deaths_ships, 0) +
                    COALESCE(s.deaths_sams, 0) +
                    COALESCE(s.deaths_ground, 0)
                ), 0)::BIGINT AS deaths,
                COALESCE(SUM(
                    COALESCE(s.kills_planes, 0) +
                    COALESCE(s.kills_helicopters, 0)
                ), 0)::BIGINT AS air_kills
            FROM statistics s
            JOIN missions m ON m.id = s.mission_id
            JOIN campaigns c ON c.id = %s
            JOIN campaigns_servers cs
              ON cs.campaign_id = c.id AND cs.server_name = m.server_name
            WHERE s.player_ucid = %s
              AND (%s::TEXT[] IS NULL OR m.server_name = ANY(%s::TEXT[]))
              AND tsrange(
                    s.hop_on,
                    -- GREATEST: the bot's close_all_statistics can leave hop_off < hop_on,
                    -- and an inverted tsrange raises, which used to stop the whole scan.
                    GREATEST(s.hop_on, COALESCE(s.hop_off, NOW() AT TIME ZONE 'utc')),
                    '[)'
                  ) && tsrange(
                    c.start,
                    COALESCE(c.stop, NOW() AT TIME ZONE 'utc'),
                    '[)'
                  )
        """, (
            normalized_aircraft,
            campaign['id'],
            ucid,
            scope_servers,
            scope_servers,
        ))
        row = await cursor.fetchone()
        rescues = await self._campaign_rescues(cursor, ucid, campaign['id'], scope_servers)
        return campaign, CampaignMetrics(
            flight_seconds=int(row['flight_seconds'] or 0),
            cargo_seconds=int(row['cargo_seconds'] or 0),
            kills=int(row['kills'] or 0),
            deaths=int(row['deaths'] or 0),
            air_kills=int(row['air_kills'] or 0),
            rescues=rescues,
        ), scope_server

    @staticmethod
    async def _csar_installed(cursor) -> bool:
        await cursor.execute("SELECT to_regclass('jsh_csar_rescues') IS NOT NULL AS present")
        return bool((await cursor.fetchone())['present'])

    async def _campaign_rescues(
        self,
        cursor,
        ucid: str,
        campaign_id: int,
        scope_servers: list[str] | None,
    ) -> int:
        """
        Pilots rescued plus enemy pilots captured (jsh_csar's RedPilot rows),
        inside the campaign's window and on its servers. 0 without jsh_csar.
        """
        if not await self._csar_installed(cursor):
            return 0
        await cursor.execute("""
            SELECT COALESCE(SUM(r.rescues), 0)::BIGINT AS rescues
            FROM jsh_csar_rescues r
            JOIN campaigns c ON c.id = %s
            JOIN campaigns_servers cs
              ON cs.campaign_id = c.id AND cs.server_name = r.server_name
            WHERE r.player_ucid = %s
              AND (%s::TEXT[] IS NULL OR r.server_name = ANY(%s::TEXT[]))
              AND r.rescued_at >= c.start
              AND r.rescued_at < COALESCE(c.stop, 'infinity'::TIMESTAMP)
        """, (campaign_id, ucid, scope_servers, scope_servers))
        return int((await cursor.fetchone())['rescues'] or 0)

    async def _state_for_rule(self, cursor, ucid: str, rule_key: str) -> tuple[bool, dict]:
        await cursor.execute("""
            INSERT INTO awardautomation_state
                (player_ucid, rule_key, state, cycle_number)
            VALUES (%s, %s, %s, 1)
            ON CONFLICT (player_ucid, rule_key) DO NOTHING
            RETURNING player_ucid
        """, (ucid, rule_key, CycleState.COLLECTING.value))
        newly_registered = bool(await cursor.fetchone())
        await cursor.execute("""
            SELECT state, cycle_number, last_awarded_at
            FROM awardautomation_state
            WHERE player_ucid = %s AND rule_key = %s
            FOR UPDATE
        """, (ucid, rule_key))
        return newly_registered, await cursor.fetchone()

    async def _process_one_time_stat_rule(
        self,
        cursor,
        ucid: str,
        rule_key: str,
        rule: dict[str, Any],
        campaign: dict,
        scope_server: str | None,
        qualified: bool,
        citation: str,
        reason: str,
    ) -> ProcessResult:
        snapshot = QualificationSnapshot(False, False)
        state_key = scoped_rule_state_key(rule_key, campaign['id'], scope_server)
        newly_registered, state_row = await self._state_for_rule(cursor, ucid, state_key)
        cycle_number = int(state_row['cycle_number'])
        action = one_time_milestone_action(
            CycleState(state_row['state']),
            qualified=qualified,
            newly_registered=newly_registered,
            bootstrap_existing=bool(self.get_config().get('bootstrap_existing', False)),
        )
        if action == CycleAction.BASELINE_LOCK:
            await cursor.execute("""
                UPDATE awardautomation_state
                SET state = %s, updated_at = NOW() AT TIME ZONE 'utc'
                WHERE player_ucid = %s AND rule_key = %s
            """, (CycleState.AWARDED_LOCKED.value, ucid, state_key))
            return ProcessResult(
                action, ucid, cycle_number, snapshot, rule_key=rule_key,
                reason="the requirement was already met at the first scan.",
            )
        if action == CycleAction.AWARD:
            return await self._grant_award(
                cursor,
                ucid,
                rule_key,
                cycle_number,
                snapshot,
                rule,
                citation,
                reason,
                campaign=campaign,
                state_rule_key=state_key,
            )
        return ProcessResult(action, ucid, cycle_number, snapshot, rule_key=rule_key)

    async def _process_recurring_stat_rule(
        self,
        cursor,
        ucid: str,
        rule_key: str,
        rule: dict[str, Any],
        campaign: dict,
        scope_server: str | None,
        completed: int,
        milestone_hours: int,
        metric_name: str,
        unit: str = 'hours',
    ) -> list[ProcessResult]:
        snapshot = QualificationSnapshot(False, False)
        state_key = scoped_rule_state_key(rule_key, campaign['id'], scope_server)
        newly_registered, state_row = await self._state_for_rule(cursor, ucid, state_key)
        next_cycle = int(state_row['cycle_number'])
        if not self.repeats(rule_key, rule):
            completed = min(completed, 1)             # repeat: false -- the first milestone only
        if (CycleState(state_row['state']) == CycleState.AWARDED_LOCKED
                and state_row['last_awarded_at'] is None):
            # A one-time rule's first-scan baseline, now switched to repeat:
            # baseline it again here rather than pay out past milestones.
            newly_registered = True
        baseline_cycle, award_cycles = recurring_milestone_plan(
            completed,
            next_cycle,
            newly_registered=newly_registered,
            bootstrap_existing=bool(self.get_config().get('bootstrap_existing', False)),
        )
        if baseline_cycle is not None:
            await cursor.execute("""
                UPDATE awardautomation_state
                SET state = %s, cycle_number = %s,
                    updated_at = NOW() AT TIME ZONE 'utc'
                WHERE player_ucid = %s AND rule_key = %s
            """, (
                CycleState.COLLECTING.value,
                baseline_cycle,
                ucid,
                state_key,
            ))
            return [ProcessResult(
                CycleAction.BASELINE_LOCK,
                ucid,
                baseline_cycle,
                snapshot,
                rule_key=rule_key,
                reason=f"existing progress was baselined through milestone {completed}.",
            )]

        if not award_cycles:
            return [ProcessResult(
                CycleAction.NONE,
                ucid,
                next_cycle,
                snapshot,
                rule_key=rule_key,
            )]

        results: list[ProcessResult] = []
        scope_label = f"server {scope_server}" if scope_server else "the full campaign"
        for cycle_number in award_cycles:
            threshold_hours = cycle_number * milestone_hours
            result = await self._grant_award(
                cursor,
                ucid,
                rule_key,
                cycle_number,
                snapshot,
                rule,
                (
                    f"Automatically awarded for reaching {threshold_hours:,} {metric_name} "
                    f"{unit} across {scope_label} (milestone {cycle_number})."
                ),
                f"reached {threshold_hours:,} {metric_name} {unit} across {scope_label}.",
                campaign=campaign,
                state_after=CycleState.COLLECTING,
                cycle_after=cycle_number + 1,
                state_rule_key=state_key,
            )
            results.append(result)
        return results

    async def process_stat_milestones(self, ucid: str) -> list[ProcessResult]:
        rules = self.stat_rules()
        if not rules:
            return []

        results: list[ProcessResult] = []
        empty_snapshot = QualificationSnapshot(False, False)
        cargo_by_scope = {
            self._scope_cache_key(rule): list(rule.get('aircraft_types', []))
            for rule_key, rule in rules
            if rule_key == 'airmans_medal'
        }

        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                metrics_cache: dict[
                    str,
                    tuple[dict | None, CampaignMetrics | None, str | None],
                ] = {}
                for rule_key, rule in rules:
                    scope_key = self._scope_cache_key(rule)
                    if scope_key not in metrics_cache:
                        try:
                            metrics_cache[scope_key] = await self._campaign_metrics(
                                cursor,
                                ucid,
                                rule_key,
                                rule,
                                cargo_by_scope.get(scope_key, []),
                            )
                        except RuntimeError as ex:
                            # A misconfigured server scope (unknown server, an
                            # instance name now matching two servers, a server
                            # outside the campaign) disables THIS rule only.
                            # It used to abort -- and roll back -- every other
                            # statistical rule for every pilot, every scan.
                            metrics_cache[scope_key] = ex
                    cached = metrics_cache[scope_key]
                    if isinstance(cached, RuntimeError):
                        results.append(ProcessResult(
                            CycleAction.NONE, ucid, 1, empty_snapshot,
                            detail=f"Rule skipped: {cached}", rule_key=rule_key,
                        ))
                        continue
                    campaign, metrics, scope_server = cached
                    if not campaign or not metrics:
                        results.append(ProcessResult(
                            CycleAction.NONE,
                            ucid,
                            1,
                            empty_snapshot,
                            detail=(
                                f"Campaign ID {self.campaign_id()} does not exist or is not active "
                                "for statistical awards."
                            ),
                            rule_key=rule_key,
                        ))
                        continue

                    if rule_key == 'air_force_cross' and self.repeats(rule_key, rule):
                        minimum_hours = int(rule.get('minimum_flight_hours', 1000))
                        kd_ratio_over = float(rule.get('kd_ratio_over', 50))
                        # Every further `minimum_flight_hours`, while the K/D holds.
                        above = kill_death_ratio(metrics.kills, metrics.deaths) > kd_ratio_over
                        results.extend(await self._process_recurring_stat_rule(
                            cursor, ucid, rule_key, rule, campaign, scope_server,
                            completed_milestones(metrics.flight_seconds, minimum_hours * 3600) if above else 0,
                            minimum_hours, 'flight', f'hours with a K/D over {kd_ratio_over:g}',
                        ))
                    elif rule_key == 'aerial_achievement' and self.repeats(rule_key, rule):
                        required_kills = int(rule.get('air_kills', 50))
                        # Every further `air_kills` air-to-air kills.
                        results.extend(await self._process_recurring_stat_rule(
                            cursor, ucid, rule_key, rule, campaign, scope_server,
                            completed_milestones(metrics.air_kills, required_kills),
                            required_kills, 'air-to-air', 'kills',
                        ))
                    elif rule_key == 'air_force_cross':
                        minimum_hours = int(rule.get('minimum_flight_hours', 1000))
                        kd_ratio_over = float(rule.get('kd_ratio_over', 50))
                        scope_label = (
                            f"server {scope_server}" if scope_server else "the full campaign"
                        )
                        results.append(await self._process_one_time_stat_rule(
                            cursor,
                            ucid,
                            rule_key,
                            rule,
                            campaign,
                            scope_server,
                            air_force_cross_qualified(
                                flight_seconds=metrics.flight_seconds,
                                kills=metrics.kills,
                                deaths=metrics.deaths,
                                minimum_flight_hours=minimum_hours,
                                kd_ratio_over=kd_ratio_over,
                            ),
                            (
                                "Automatically awarded for exceeding a "
                                f"{kd_ratio_over:g} K/D ratio with at least "
                                f"{minimum_hours:,} flight hours across {scope_label}."
                            ),
                            (
                                f"exceeded a {kd_ratio_over:g} K/D ratio after "
                                f"{minimum_hours:,} flight hours across {scope_label}."
                            ),
                        ))
                    elif rule_key == 'aerial_achievement':
                        required_kills = int(rule.get('air_kills', 50))
                        scope_label = (
                            f"server {scope_server}" if scope_server else "the full campaign"
                        )
                        results.append(await self._process_one_time_stat_rule(
                            cursor,
                            ucid,
                            rule_key,
                            rule,
                            campaign,
                            scope_server,
                            metrics.air_kills >= required_kills,
                            (
                                f"Automatically awarded for reaching {required_kills:,} "
                                f"air-to-air kills across {scope_label}."
                            ),
                            f"reached {required_kills:,} air-to-air kills across {scope_label}.",
                        ))
                    elif rule_key == 'air_commendation':
                        per_award = int(rule.get('rescues_per_award', 100))
                        # Every further `rescues_per_award` rescued or captured
                        # pilots; repeat: false caps it at the first.
                        results.extend(await self._process_recurring_stat_rule(
                            cursor, ucid, rule_key, rule, campaign, scope_server,
                            completed_milestones(metrics.rescues, per_award),
                            per_award, 'rescued or captured', 'pilots',
                        ))
                    elif rule_key == 'airmans_medal':
                        hours_per_award = int(rule.get('hours_per_award', 150))
                        results.extend(await self._process_recurring_stat_rule(
                            cursor,
                            ucid,
                            rule_key,
                            rule,
                            campaign,
                            scope_server,
                            completed_milestones(
                                metrics.cargo_seconds,
                                hours_per_award * 3600,
                            ),
                            hours_per_award,
                            "cargo-flight",
                        ))
                    elif rule_key == 'combat_action':
                        hours_per_award = int(rule.get('hours_per_award', 500))
                        results.extend(await self._process_recurring_stat_rule(
                            cursor,
                            ucid,
                            rule_key,
                            rule,
                            campaign,
                            scope_server,
                            completed_milestones(
                                metrics.flight_seconds,
                                hours_per_award * 3600,
                            ),
                            hours_per_award,
                            "flight",
                        ))

        return results

    async def process_player(self, ucid: str) -> ProcessResult:
        config = self.get_config()
        if not config.get('enabled', True) or not self.combat_config().get('enabled', True):
            return ProcessResult(
                CycleAction.NONE, ucid, 1,
                QualificationSnapshot(False, False),
                detail="Automation or Combat Readiness rule is disabled."
            )

        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                campaign = await self._active_campaign(cursor)
                if not campaign:
                    return ProcessResult(
                        CycleAction.NONE,
                        ucid,
                        1,
                        QualificationSnapshot(False, False),
                        detail=(
                            f"Campaign ID {self.campaign_id()} does not exist or is not active; "
                            "Combat Readiness processing is paused."
                        ),
                    )
                snapshot = await self._qualification_snapshot(cursor, ucid)
                await cursor.execute("""
                    INSERT INTO awardautomation_state
                        (player_ucid, rule_key, state, cycle_number)
                    VALUES (%s, %s, %s, 1)
                    ON CONFLICT (player_ucid, rule_key) DO NOTHING
                    RETURNING player_ucid
                """, (ucid, RULE_KEY, CycleState.COLLECTING.value))
                newly_registered = bool(await cursor.fetchone())

                await cursor.execute("""
                    SELECT state, cycle_number, last_awarded_at
                    FROM awardautomation_state
                    WHERE player_ucid = %s AND rule_key = %s
                    FOR UPDATE
                """, (ucid, RULE_KEY))
                state_row = await cursor.fetchone()
                state = CycleState(state_row['state'])
                cycle_number = int(state_row['cycle_number'])
                action = combat_readiness_action(
                    state,
                    snapshot,
                    newly_registered=newly_registered,
                    bootstrap_existing=bool(config.get('bootstrap_existing', False)),
                )
                if (action == CycleAction.RESET and state_row['last_awarded_at'] is not None
                        and not self.repeats(RULE_KEY, self.combat_config())):
                    action = CycleAction.NONE      # repeat: false -- awarded once, stays awarded

                if action == CycleAction.BASELINE_LOCK:
                    await cursor.execute("""
                        UPDATE awardautomation_state
                        SET state = %s, updated_at = NOW() AT TIME ZONE 'utc'
                        WHERE player_ucid = %s AND rule_key = %s
                    """, (CycleState.AWARDED_LOCKED.value, ucid, RULE_KEY))
                    return ProcessResult(action, ucid, cycle_number, snapshot)

                if action == CycleAction.RESET:
                    cycle_number += 1
                    await cursor.execute("""
                        UPDATE awardautomation_state
                        SET state = %s, cycle_number = %s,
                            last_reset_at = NOW() AT TIME ZONE 'utc',
                            updated_at = NOW() AT TIME ZONE 'utc'
                        WHERE player_ucid = %s AND rule_key = %s
                    """, (
                        CycleState.COLLECTING.value, cycle_number, ucid, RULE_KEY
                    ))
                    return ProcessResult(action, ucid, cycle_number, snapshot)

                if action == CycleAction.AWARD:
                    return await self._grant_award(
                        cursor,
                        ucid,
                        RULE_KEY,
                        cycle_number,
                        snapshot,
                        self.combat_config(),
                        (
                            "Automatically awarded after earning valid AAR and IFR qualifications "
                            f"(Combat Readiness cycle {cycle_number})."
                        ),
                        "now holds valid AAR and IFR qualifications.",
                        campaign=campaign,
                    )

                return ProcessResult(action, ucid, cycle_number, snapshot)

    async def _hardcore_streak(
        self,
        cursor,
        ucid: str,
        campaign_id: int,
        server_names: list[str],
    ) -> int:
        # One streak across all Hardcore servers, newest session first.
        await cursor.execute("""
            SELECT hardcore_at_start, hardcore_revoked, gross_half_units
            FROM hardcore_sessions
            WHERE player_ucid = %s
              AND settled = TRUE
              AND campaign_id = %s
              AND server_name = ANY(%s::TEXT[])
            ORDER BY COALESCE(settled_at, connected_at) DESC, id DESC
        """, (ucid, campaign_id, server_names))
        return hardcore_session_streak(await cursor.fetchall())

    async def process_hardcore_milestones(self, ucid: str) -> list[ProcessResult]:
        if not self.hardcore_available():
            return []

        results: list[ProcessResult] = []
        empty_snapshot = QualificationSnapshot(False, False)
        bootstrap_existing = bool(self.get_config().get('bootstrap_existing', False))

        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                campaign = await self._active_campaign(cursor)
                if not campaign:
                    return [ProcessResult(
                        CycleAction.NONE,
                        ucid,
                        1,
                        empty_snapshot,
                        detail=(
                            f"Campaign ID {self.campaign_id()} does not exist or is not active "
                            "for Hardcore awards."
                        ),
                        rule_key=rule_key,
                    ) for rule_key, _ in self.hardcore_rules()]

                server_names = await self._resolve_hardcore_servers(cursor)
                server_name = ', '.join(server_names)
                streak = await self._hardcore_streak(
                    cursor, ucid, campaign['id'], server_names
                )

                for rule_key, rule in self.hardcore_rules():
                    required_sessions = max(1, int(rule.get('sessions', 1)))
                    await cursor.execute("""
                        INSERT INTO awardautomation_state
                            (player_ucid, rule_key, state, cycle_number)
                        VALUES (%s, %s, %s, 1)
                        ON CONFLICT (player_ucid, rule_key) DO NOTHING
                        RETURNING player_ucid
                    """, (ucid, rule_key, CycleState.COLLECTING.value))
                    newly_registered = bool(await cursor.fetchone())

                    await cursor.execute("""
                        SELECT state, cycle_number, last_awarded_at
                        FROM awardautomation_state
                        WHERE player_ucid = %s AND rule_key = %s
                        FOR UPDATE
                    """, (ucid, rule_key))
                    state_row = await cursor.fetchone()
                    cycle_number = int(state_row['cycle_number'])
                    action = hardcore_milestone_action(
                        CycleState(state_row['state']),
                        streak=streak,
                        required_sessions=required_sessions,
                        newly_registered=newly_registered,
                        bootstrap_existing=bootstrap_existing,
                        # repeat: true -- once the streak breaks, a new one can earn it again.
                        previously_awarded=(state_row['last_awarded_at'] is not None
                                            and not self.repeats(rule_key, rule)),
                    )
                    if action == CycleAction.NONE:
                        continue

                    if action == CycleAction.RESET:
                        cycle_number += 1
                        await cursor.execute("""
                            UPDATE awardautomation_state
                            SET state = %s, cycle_number = %s,
                                last_reset_at = NOW() AT TIME ZONE 'utc',
                                updated_at = NOW() AT TIME ZONE 'utc'
                            WHERE player_ucid = %s AND rule_key = %s
                        """, (
                            CycleState.COLLECTING.value, cycle_number, ucid, rule_key
                        ))
                        results.append(ProcessResult(
                            CycleAction.RESET,
                            ucid,
                            cycle_number,
                            empty_snapshot,
                            rule_key=rule_key,
                            reason="the inherited Hardcore streak ended; a new streak can now qualify.",
                        ))
                        continue

                    if action == CycleAction.BASELINE_LOCK:
                        await cursor.execute("""
                            UPDATE awardautomation_state
                            SET state = %s, updated_at = NOW() AT TIME ZONE 'utc'
                            WHERE player_ucid = %s AND rule_key = %s
                        """, (CycleState.AWARDED_LOCKED.value, ucid, rule_key))
                        results.append(ProcessResult(
                            CycleAction.BASELINE_LOCK,
                            ucid,
                            cycle_number,
                            empty_snapshot,
                            rule_key=rule_key,
                            reason=f"already had a {streak}-session Hardcore streak at first scan.",
                        ))
                        continue

                    results.append(await self._grant_award(
                        cursor,
                        ucid,
                        rule_key,
                        cycle_number,
                        empty_snapshot,
                        rule,
                        (
                            f"Automatically awarded for maintaining Hardcore status through "
                            f"{required_sessions} consecutive qualifying sessions on "
                            f"{server_name} in campaign {campaign['name']}."
                        ),
                        (
                            f"completed {required_sessions} consecutive qualifying Hardcore sessions "
                            f"on {server_name} without Hardcore being revoked."
                        ),
                        campaign=campaign,
                    ))

        return results

    async def _sync_online_credits(self, ucid: str) -> None:
        for server in self.bot.servers.values():
            player = server.get_player(ucid=ucid)
            if not player or not hasattr(player, 'get_points'):
                continue
            points = await player.get_points()
            await server.send_to_dcs({
                'command': 'updateUserPoints',
                'ucid': ucid,
                'points': points,
            })

    async def _announce(self, result: ProcessResult) -> None:
        if result.action != CycleAction.AWARD:
            return
        await self._sync_online_credits(result.ucid)
        member = await self.bot.get_member_by_ucid(result.ucid)
        pilot_name = member.display_name if member else result.ucid
        message = (
            f"{pilot_name} earned {result.award_name} and received "
            f"{result.credited_amount:,} campaign credits."
        )
        self.log.info(message)
        await self.bot.audit(message, user=member or result.ucid)

        embed = discord.Embed(
            title=_("{} Awarded").format(result.award_name),
            description=f"{pilot_name} {result.reason or _('met the configured award criteria.')}",
            color=discord.Color.gold(),
        )
        embed.add_field(name=_("Credits"), value=f"+{result.credited_amount:,}")
        embed.add_field(name=_("Campaign"), value=result.campaign_name or _('Unknown'))
        embed.set_footer(text=result.rule_key.replace('_', ' ').title())

        config = self.get_config()
        if member and config.get('notify_pilot', True):
            try:
                await member.send(embed=embed)
            except (discord.Forbidden, discord.HTTPException):
                self.log.debug("Could not DM automatic award to %s.", pilot_name)

        # The announcer posts every Logbook award, this one included, with its
        # ribbon; posting here too would show it twice.
        channel_id = None if self.announce_channel_id() else config.get('notify_channel')
        if channel_id:
            channel = self.bot.get_channel(int(channel_id))
            if channel and hasattr(channel, 'send'):
                # Name the pilot so the post reads as theirs in a public channel.
                await channel.send(content=member.mention if member else None, embed=embed)
            else:
                self.log.warning("Award notification channel %s was not found.", channel_id)

    async def reverse_revoked(self, ucid: str | None = None) -> int:
        """
        Take back the credits of automatic awards an admin has revoked.

        Logbook's `/award revoke` only deletes the award row. Every ledger row
        whose logbook award is gone is reversed once: the credits it actually
        paid come off the pilot's balance in that campaign (never below 0),
        with a credits_log entry. The cycle stays used, so a revoked medal is
        not awarded again.
        """
        reversed_count = 0
        touched: set[str] = set()
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("""
                    SELECT l.id, l.player_ucid, l.campaign_id, l.credited_amount,
                           l.rule_key, l.cycle_number, a.name AS award_name
                    FROM awardautomation_ledger l
                    JOIN logbook_awards a ON a.id = l.award_id
                    WHERE l.revoked_at IS NULL
                      AND l.award_granted_at IS NOT NULL
                      AND (%s::TEXT IS NULL OR l.player_ucid = %s)
                      AND NOT EXISTS (
                          SELECT 1 FROM logbook_pilot_awards p
                          WHERE p.player_ucid = l.player_ucid
                            AND p.award_id = l.award_id
                            AND p.granted_at = l.award_granted_at
                      )
                    ORDER BY l.id
                    FOR UPDATE OF l
                """, (ucid, ucid))
                for row in await cursor.fetchall():
                    await cursor.execute("""
                        SELECT points FROM credits
                        WHERE campaign_id = %s AND player_ucid = %s
                        FOR UPDATE
                    """, (row['campaign_id'], row['player_ucid']))
                    current = await cursor.fetchone()
                    old_points = int(current['points']) if current else 0
                    taken = min(old_points, int(row['credited_amount']))
                    if current and taken:
                        await cursor.execute("""
                            UPDATE credits SET points = %s
                            WHERE campaign_id = %s AND player_ucid = %s
                        """, (old_points - taken, row['campaign_id'], row['player_ucid']))
                        await cursor.execute("""
                            INSERT INTO credits_log
                                (campaign_id, event, player_ucid, old_points, new_points, remark)
                            VALUES (%s, 'award_revoked', %s, %s, %s, %s)
                        """, (
                            row['campaign_id'], row['player_ucid'], old_points, old_points - taken,
                            f"Award revoked: {row['award_name']} "
                            f"({row['rule_key']}, cycle {row['cycle_number']})"
                        ))
                    await cursor.execute("""
                        UPDATE awardautomation_ledger
                        SET revoked_at = NOW() AT TIME ZONE 'utc', revoked_amount = %s
                        WHERE id = %s
                    """, (taken, row['id']))
                    reversed_count += 1
                    touched.add(row['player_ucid'])
                    message = (f"{row['award_name']} was revoked from {row['player_ucid']}; "
                               f"{taken:,} campaign credits taken back.")
                    self.log.info(message)
                    await self.bot.audit(message)
        for player_ucid in touched:
            await self._sync_online_credits(player_ucid)
        return reversed_count


    # ------------------------------------------------------------ server boosts
    BOOST_TYPES = ('premium_guild_subscription', 'premium_guild_tier_1',
                   'premium_guild_tier_2', 'premium_guild_tier_3')

    def boost_cfg(self) -> dict:
        return self.get_config().get('boosts') or {}

    def _is_boost(self, message) -> bool:
        kind = getattr(message.type, 'name', str(message.type))
        return kind in self.BOOST_TYPES and message.channel.id == int(self.boost_cfg().get('channel', 0))

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not self.boost_cfg().get('enabled') or not self._is_boost(message):
            return
        await self._record_boosts([message])
        task = asyncio.create_task(self.sync_boosts())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _record_boosts(self, messages) -> int:
        rows = [(m.id, m.author.id, boosts.boosts_in_message(m.content), m.created_at.replace(tzinfo=None))
                for m in messages]
        if not rows:
            return 0
        async with self.apool.connection() as conn:
            async with conn.cursor() as cursor:
                for row in rows:
                    await cursor.execute("""
                        INSERT INTO awardautomation_boost_messages (message_id, discord_id, boosts, posted_at)
                        VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING
                    """, row)
        return len(rows)

    async def backfill_boosts(self) -> int:
        """Read boost messages posted since the last one recorded (all of them, first time)."""
        channel = self.bot.get_channel(int(self.boost_cfg().get('channel', 0)))
        if channel is None or not hasattr(channel, 'history'):
            self.log.warning("AwardAutomation boosts.channel %s was not found.", self.boost_cfg().get('channel'))
            return 0
        async with self.apool.connection() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute("SELECT MAX(message_id) FROM awardautomation_boost_messages")
                last = (await cursor.fetchone())[0]
        after = discord.Object(id=int(last)) if last else None
        found = [m async for m in channel.history(limit=None, after=after, oldest_first=True) if self._is_boost(m)]
        return await self._record_boosts(found)

    @tasks.loop(minutes=5)
    async def boost_loop(self):
        try:
            await self.backfill_boosts()
            await self.sync_boosts()
        except Exception:
            self.log.exception("AwardAutomation could not check server boosts; retrying in 5 minutes.")

    @boost_loop.before_loop
    async def before_boost_loop(self):
        await self.bot.wait_until_ready()

    async def _boost_counts(self, cursor, guild) -> dict[int, tuple[int, Any]]:
        """discord id -> (boosts in the current run, premium_since), for current boosters
        and anyone still holding a boost medal."""
        await cursor.execute("SELECT discord_id, posted_at, boosts FROM awardautomation_boost_messages")
        posted: dict[int, list] = {}
        for row in await cursor.fetchall():
            posted.setdefault(int(row['discord_id']), []).append((row['posted_at'], int(row['boosts'])))
        await cursor.execute("SELECT discord_id, boosts, premium_since FROM awardautomation_boost_override")
        overrides = {int(r['discord_id']): r for r in await cursor.fetchall()}
        out = {}
        for member in getattr(guild, 'premium_subscribers', []) or []:
            since = member.premium_since
            count = boosts.boost_count(posted.get(member.id, []), since)
            o = overrides.get(member.id)
            if o and since and o['premium_since'] and boosts._utc(o['premium_since']) == boosts._utc(since):
                count = int(o['boosts'])
            out[member.id] = (count, since)
        return out

    async def sync_boosts(self) -> tuple[int, int]:
        """
        Give every boost tier a member reaches its medal and credits, and take
        both back from anyone below it. Revoking deletes the Logbook row;
        reverse_revoked then takes the credits back as for /award revoke.
        """
        cfg = self.boost_cfg()
        if not cfg.get('enabled') or not self.bot.guilds:
            return 0, 0
        tiers = boosts.parse_tiers(cfg.get('tiers'))
        keys = [t.rule_key for t in tiers]
        granted = removed = 0
        async with self._scan_lock:
            async with self.apool.connection() as conn:
                async with conn.cursor(row_factory=dict_row) as cursor:
                    counts = await self._boost_counts(cursor, self.bot.guilds[0])
                    # Medals held now, by discord id.
                    await cursor.execute("""
                        SELECT l.id, l.player_ucid, l.rule_key, l.award_id, l.award_granted_at, l.granted_at,
                               p.discord_id
                        FROM awardautomation_ledger l
                        JOIN players p ON p.ucid = l.player_ucid
                        WHERE l.rule_key = ANY(%s) AND l.revoked_at IS NULL
                    """, (keys,))
                    held: dict[int, list] = {}
                    for row in await cursor.fetchall():
                        held.setdefault(int(row['discord_id']), []).append(row)
                    campaign = await self._active_campaign(cursor)
                    for discord_id in set(counts) | set(held):
                        count, since = counts.get(discord_id, (0, None))
                        due = boosts.tiers_due(count, tiers)
                        mine = held.get(discord_id, [])
                        for row in mine:
                            if row['rule_key'] not in due:
                                await cursor.execute("""
                                    DELETE FROM logbook_pilot_awards
                                    WHERE player_ucid = %s AND award_id = %s AND granted_at = %s
                                """, (row['player_ucid'], row['award_id'], row['award_granted_at']))
                                removed += 1
                        if not campaign or not due:
                            continue
                        ucid = await self._ucid_for_discord(cursor, discord_id)
                        if not ucid:
                            continue
                        for tier in tiers:
                            if tier.rule_key not in due or any(r['rule_key'] == tier.rule_key for r in mine):
                                continue
                            # An admin revoked it during this run of boosting: leave it revoked.
                            await cursor.execute("""
                                SELECT 1 FROM awardautomation_ledger
                                WHERE player_ucid = %s AND rule_key = %s AND granted_at >= %s
                            """, (ucid, tier.rule_key, (since or datetime.now(timezone.utc)).replace(tzinfo=None)))
                            if await cursor.fetchone():
                                continue
                            if await self._grant_boost(cursor, ucid, tier, campaign):
                                granted += 1
            if removed:
                await self.reverse_revoked()        # takes the removed medals' credits back
        return granted, removed

    @staticmethod
    async def _ucid_for_discord(cursor, discord_id: int) -> str | None:
        await cursor.execute("""
            SELECT ucid FROM players WHERE discord_id = %s AND discord_id > 0
            ORDER BY last_seen DESC NULLS LAST LIMIT 1
        """, (discord_id,))
        row = await cursor.fetchone()
        return row['ucid'] if row else None

    async def _grant_boost(self, cursor, ucid: str, tier, campaign: dict) -> bool:
        key = tier.award.strip()
        await cursor.execute("SELECT id, name FROM logbook_awards WHERE LOWER(name) = LOWER(%s) OR id::TEXT = %s",
                             (key, key))
        award = await cursor.fetchone()
        if not award:
            self.log.warning("AwardAutomation boost tier %s: Logbook award %r not found.", tier.boosts, tier.award)
            return False
        await cursor.execute("""
            SELECT COALESCE(MAX(cycle_number), 0) + 1 AS n FROM awardautomation_ledger
            WHERE player_ucid = %s AND rule_key = %s
        """, (ucid, tier.rule_key))
        cycle = (await cursor.fetchone())['n']
        # Already holds this medal (granted by hand before boosts were automated):
        # take it over instead of granting a second one or paying again. It is
        # removed when the boosts lapse; credits come back only if the bot paid
        # them (manual_rewards), through that payment's own ledger row.
        await cursor.execute("""
            SELECT pa.granted_at FROM logbook_pilot_awards pa
            WHERE pa.player_ucid = %s AND pa.award_id = %s
              AND NOT EXISTS (SELECT 1 FROM awardautomation_ledger l
                              WHERE l.player_ucid = pa.player_ucid AND l.award_id = pa.award_id
                                AND l.award_granted_at = pa.granted_at AND l.rule_key LIKE 'boost:%%'
                                AND l.revoked_at IS NULL)
            ORDER BY pa.granted_at DESC LIMIT 1
        """, (ucid, award['id']))
        existing = await cursor.fetchone()
        if existing:
            await cursor.execute("""
                INSERT INTO awardautomation_ledger
                    (player_ucid, rule_key, cycle_number, award_id, campaign_id, configured_credit_reward,
                     credited_amount, old_credits, new_credits, award_granted_at)
                VALUES (%s, %s, %s, %s, %s, %s, 0, 0, 0, %s)
            """, (ucid, tier.rule_key, cycle, award['id'], campaign['id'], tier.credits, existing['granted_at']))
            self.log.info("AwardAutomation: %s already holds %s; it now follows their boosts, nothing paid.",
                          ucid, award['name'])
            return False
        await cursor.execute("""
            INSERT INTO credits (campaign_id, player_ucid, points) VALUES (%s, %s, 0)
            ON CONFLICT (campaign_id, player_ucid) DO NOTHING
        """, (campaign['id'], ucid))
        await cursor.execute("SELECT points FROM credits WHERE campaign_id = %s AND player_ucid = %s FOR UPDATE",
                             (campaign['id'], ucid))
        old = int((await cursor.fetchone())['points'])
        cap = self._credit_cap()
        new = old + tier.credits if cap is None else min(old + tier.credits, cap)
        citation = f"For boosting the Hangar {tier.boosts} times."
        await cursor.execute("""
            INSERT INTO logbook_pilot_awards (player_ucid, award_id, granted_by, granted_at, citation)
            VALUES (%s, %s, NULL, NOW() AT TIME ZONE 'utc', %s) RETURNING granted_at
        """, (ucid, award['id'], citation))
        granted_at = (await cursor.fetchone())['granted_at']
        await cursor.execute("""
            INSERT INTO awardautomation_ledger
                (player_ucid, rule_key, cycle_number, award_id, campaign_id, configured_credit_reward,
                 credited_amount, old_credits, new_credits, award_granted_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (ucid, tier.rule_key, cycle, award['id'], campaign['id'], tier.credits,
              max(0, new - old), old, new, granted_at))
        await cursor.execute("UPDATE credits SET points = %s WHERE campaign_id = %s AND player_ucid = %s",
                             (new, campaign['id'], ucid))
        await cursor.execute("""
            INSERT INTO credits_log (campaign_id, event, player_ucid, old_points, new_points, remark)
            VALUES (%s, 'award', %s, %s, %s, %s)
        """, (campaign['id'], ucid, old, new, f"Boost reward: {award['name']} ({tier.boosts} boosts)"))
        message = f"{award['name']} granted to {ucid} for {tier.boosts} server boosts: {new - old:,} credits."
        self.log.info(message)
        await self.bot.audit(message)
        await self._sync_online_credits(ucid)
        return True

    @awardautomation.command(name="boosts", description=_("Show or correct a member's server boosts"))
    @app_commands.guild_only()
    @utils.app_has_role('DCS Admin')
    @app_commands.describe(user=_("The booster"),
                           count=_("Their real number of boosts; leave empty to show what the bot counts"))
    async def automation_boosts(self, interaction: discord.Interaction, user: discord.Member,
                                count: app_commands.Range[int, 0, 100] | None = None):
        await interaction.response.defer(ephemeral=True)
        if count is not None:
            if user.premium_since is None and count:
                await interaction.followup.send(_("{} is not boosting.").format(user.display_name), ephemeral=True)
                return
            async with self.apool.connection() as conn:
                async with conn.cursor() as cursor:
                    await cursor.execute("""
                        INSERT INTO awardautomation_boost_override (discord_id, boosts, premium_since)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (discord_id) DO UPDATE SET boosts = excluded.boosts,
                                                               premium_since = excluded.premium_since
                    """, (user.id, count, user.premium_since.replace(tzinfo=None) if user.premium_since else None))
            await self.sync_boosts()
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                counted = (await self._boost_counts(cursor, interaction.guild)).get(user.id, (0, None))[0]
        await interaction.followup.send(
            _("{name}: {n} boost(s) in the current run.").format(name=user.display_name, n=counted)
            + (_(" Set by an admin; it resets when they stop boosting.") if count is not None else ''),
            ephemeral=True)

    def manual_rewards(self) -> dict[str, int]:
        """`manual_rewards`: Logbook award name (any case) or ID -> credits."""
        out = {}
        for key, value in (self.get_config().get('manual_rewards') or {}).items():
            try:
                if int(value) > 0:
                    out[str(key).strip().lower()] = int(value)
            except (TypeError, ValueError):
                self.log.warning("AwardAutomation manual_rewards[%r] is not a number; ignored.", key)
        return out

    async def pay_manual(self, now: datetime | None = None) -> int:
        """
        Pay `manual_rewards` for awards granted outside this plugin's rules
        (an admin's /award grant, jsh_awards, ...). Each Logbook row is paid
        once, through the same ledger as automatic awards, so `/award revoke`
        takes the credits back. Rows older than `announce.lookback_hours` when
        first seen are not paid, so turning this on pays nothing historical.
        """
        rewards = self.manual_rewards()
        if not rewards:
            return 0
        now = now or datetime.now(timezone.utc)
        lookback = float(self.announce_cfg().get('lookback_hours', 72))
        paid: list[str] = []
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                campaign = await self._active_campaign(cursor)
                if not campaign:
                    return 0
                await cursor.execute("""
                    SELECT pa.player_ucid, pa.award_id, pa.granted_at, a.name
                    FROM logbook_pilot_awards pa
                    JOIN logbook_awards a ON a.id = pa.award_id
                    JOIN players p ON p.ucid = pa.player_ucid
                    WHERE pa.granted_at >= (NOW() AT TIME ZONE 'utc') - make_interval(secs => %s)
                      AND NOT EXISTS (SELECT 1 FROM awardautomation_ledger l
                                      WHERE l.player_ucid = pa.player_ucid AND l.award_id = pa.award_id
                                        AND l.award_granted_at = pa.granted_at)
                    ORDER BY pa.granted_at
                """, (lookback * 3600,))
                for row in await cursor.fetchall():
                    reward = rewards.get(row['name'].strip().lower(), rewards.get(str(row['award_id'])))
                    if not reward:
                        continue
                    ucid, rule_key = row['player_ucid'], f"manual:{row['award_id']}"
                    await cursor.execute("""
                        SELECT COALESCE(MAX(cycle_number), 0) + 1 AS n FROM awardautomation_ledger
                        WHERE player_ucid = %s AND rule_key = %s
                    """, (ucid, rule_key))
                    cycle = (await cursor.fetchone())['n']
                    await cursor.execute("""
                        INSERT INTO credits (campaign_id, player_ucid, points) VALUES (%s, %s, 0)
                        ON CONFLICT (campaign_id, player_ucid) DO NOTHING
                    """, (campaign['id'], ucid))
                    await cursor.execute("""
                        SELECT points FROM credits WHERE campaign_id = %s AND player_ucid = %s FOR UPDATE
                    """, (campaign['id'], ucid))
                    old = int((await cursor.fetchone())['points'])
                    cap = self._credit_cap()
                    new = old + reward if cap is None else min(old + reward, cap)
                    await cursor.execute("""
                        INSERT INTO awardautomation_ledger
                            (player_ucid, rule_key, cycle_number, award_id, campaign_id,
                             configured_credit_reward, credited_amount, old_credits, new_credits,
                             award_granted_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (player_ucid, rule_key, cycle_number) DO NOTHING
                        RETURNING id
                    """, (ucid, rule_key, cycle, row['award_id'], campaign['id'], reward,
                          max(0, new - old), old, new, row['granted_at']))
                    if not await cursor.fetchone():
                        continue
                    await cursor.execute("""
                        UPDATE credits SET points = %s WHERE campaign_id = %s AND player_ucid = %s
                    """, (new, campaign['id'], ucid))
                    await cursor.execute("""
                        INSERT INTO credits_log (campaign_id, event, player_ucid, old_points, new_points, remark)
                        VALUES (%s, 'award', %s, %s, %s, %s)
                    """, (campaign['id'], ucid, old, new, f"Award reward: {row['name']}"))
                    paid.append(ucid)
                    message = f"{row['name']} granted to {ucid}: {new - old:,} campaign credits paid."
                    self.log.info(message)
                    await self.bot.audit(message)
        for ucid in set(paid):
            await self._sync_online_credits(ucid)
        return len(paid)

    async def scan(self, ucid: str | None = None) -> list[ProcessResult]:
        async with self._scan_lock:
            try:
                await self.reverse_revoked(ucid)
            except Exception:
                self.log.exception("AwardAutomation could not check for revoked awards.")
            if ucid is None:
                try:
                    await self.pay_manual()
                except Exception:
                    self.log.exception("AwardAutomation could not pay manually granted awards.")
            try:
                ucids = [ucid] if ucid else await self._candidate_ucids()
            except Exception:
                self.log.exception("AwardAutomation could not list candidate pilots; skipping this scan.")
                return []
            results = []
            for player_ucid in ucids:
                try:
                    result = await self.process_player(player_ucid)
                    results.append(result)
                    await self._announce(result)
                except Exception as ex:
                    self.log.exception(
                        "AwardAutomation failed while processing player %s.", player_ucid
                    )
                    results.append(ProcessResult(
                        CycleAction.NONE,
                        player_ucid,
                        1,
                        QualificationSnapshot(False, False),
                        detail=str(ex),
                    ))
                try:
                    stat_results = await self.process_stat_milestones(player_ucid)
                    results.extend(stat_results)
                    for result in stat_results:
                        await self._announce(result)
                except Exception as ex:
                    self.log.exception(
                        "Statistical award processing failed for player %s.", player_ucid
                    )
                    results.append(ProcessResult(
                        CycleAction.NONE,
                        player_ucid,
                        1,
                        QualificationSnapshot(False, False),
                        detail=f"Statistical awards unavailable: {ex}",
                        rule_key="statistics",
                    ))
                if self.hardcore_available():
                    try:
                        hardcore_results = await self.process_hardcore_milestones(player_ucid)
                        results.extend(hardcore_results)
                        for result in hardcore_results:
                            await self._announce(result)
                        self._hardcore_error_logged = False
                    except Exception as ex:
                        if not self._hardcore_error_logged:
                            self.log.error(
                                "Hardcore milestone processing failed: %s Combat Readiness will continue.", ex
                            )
                            self._hardcore_error_logged = True
                        results.append(ProcessResult(
                            CycleAction.NONE,
                            player_ucid,
                            1,
                            QualificationSnapshot(False, False),
                            detail=f"Hardcore milestones unavailable: {ex}",
                            rule_key="hardcore",
                        ))
            return results

    @tasks.loop(minutes=1)
    async def reconcile(self):
        # An exception escaping a tasks.loop stops the loop for good: automatic
        # awards would silently end until the next bot restart.
        try:
            await self.scan()
        except Exception:
            self.log.exception("AwardAutomation scan failed; retrying on the next interval.")

    @reconcile.before_loop
    async def before_reconcile(self):
        await self.bot.wait_until_ready()

    async def _status_row(self, ucid: str) -> dict:
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                snapshot = await self._qualification_snapshot(cursor, ucid)
                await cursor.execute("""
                    SELECT rule_key, state, cycle_number, last_awarded_at, last_reset_at, updated_at
                    FROM awardautomation_state
                    WHERE player_ucid = %s
                """, (ucid,))
                states = {row['rule_key']: dict(row) for row in await cursor.fetchall()}

                stat_progress: dict[str, dict[str, Any]] = {}
                stat_errors: dict[str, str] = {}
                cargo_by_scope = {
                    self._scope_cache_key(rule): list(rule.get('aircraft_types', []))
                    for rule_key, rule in self.stat_rules()
                    if rule_key == 'airmans_medal'
                }
                metrics_cache: dict[
                    str,
                    tuple[dict | None, CampaignMetrics | None, str | None],
                ] = {}
                for rule_key, rule in self.stat_rules():
                    scope_key = self._scope_cache_key(rule)
                    try:
                        if scope_key not in metrics_cache:
                            metrics_cache[scope_key] = await self._campaign_metrics(
                                cursor,
                                ucid,
                                rule_key,
                                rule,
                                cargo_by_scope.get(scope_key, []),
                            )
                        campaign, metrics, scope_server = metrics_cache[scope_key]
                        if campaign and metrics:
                            stat_progress[rule_key] = {
                                'campaign': campaign,
                                'metrics': metrics,
                                'scope_server': scope_server,
                            }
                        else:
                            stat_errors[rule_key] = _("Configured campaign is not active")
                    except Exception as ex:
                        stat_errors[rule_key] = str(ex)

        data: dict[str, Any] = {
            'snapshot': snapshot,
            'states': states,
            'stat_progress': stat_progress,
            'stat_errors': stat_errors,
            'hardcore_streak': None,
            'hardcore_error': None,
        }
        if self.hardcore_available():
            try:
                async with self.apool.connection() as conn:
                    async with conn.cursor(row_factory=dict_row) as cursor:
                        campaign = await self._active_campaign(cursor)
                        if not campaign:
                            raise RuntimeError(
                                f"Campaign ID {self.campaign_id()} is not active."
                            )
                        server_names = await self._resolve_hardcore_servers(cursor)
                        data['hardcore_streak'] = await self._hardcore_streak(
                            cursor, ucid, campaign['id'], server_names
                        )
                        data['hardcore_server'] = ', '.join(server_names)
            except Exception as ex:
                data['hardcore_error'] = str(ex)
        return data

    @awardautomation.command(name="status", description=_("Show automatic-award state for a pilot"))
    @app_commands.guild_only()
    @utils.app_has_role('DCS Admin')
    @app_commands.describe(user=_("Pilot to inspect"))
    async def automation_status(self, interaction: discord.Interaction, user: discord.Member):
        await interaction.response.defer(ephemeral=True)
        ucid = await self.bot.get_ucid_by_member(user)
        if not ucid:
            await interaction.followup.send(
                _("User {} is not linked to DCS.").format(user.display_name), ephemeral=True
            )
            return
        row = await self._status_row(ucid)
        snapshot = cast(QualificationSnapshot, row['snapshot'])
        combat_state = row['states'].get(RULE_KEY)
        embed = discord.Embed(
            title=_("Award Automation Status"),
            description=user.mention,
            color=discord.Color.blue(),
        )
        embed.add_field(
            name=_("Combat Readiness state"),
            value=(combat_state['state'].replace('_', ' ').title()
                   if combat_state else _('Not registered')),
        )
        embed.add_field(
            name=_("Combat Readiness cycle"),
            value=str(combat_state['cycle_number']) if combat_state else '—',
        )
        embed.add_field(
            name=_("Valid AAR"),
            value='\n'.join(snapshot.aar_names) if snapshot.aar_names else _('None'),
            inline=False,
        )
        embed.add_field(
            name=_("Valid IFR"),
            value='\n'.join(snapshot.ifr_names) if snapshot.ifr_names else _('None'),
            inline=False,
        )
        if combat_state and combat_state['last_awarded_at']:
            embed.add_field(
                name=_("Combat Readiness last awarded"),
                value=str(combat_state['last_awarded_at']),
                inline=False,
            )
        if combat_state and combat_state['last_reset_at']:
            embed.add_field(
                name=_("Combat Readiness last reset"),
                value=str(combat_state['last_reset_at']),
                inline=False,
            )

        statistical_lines = []
        for rule_key, rule in self.stat_rules():
            progress = row['stat_progress'].get(rule_key)
            if not progress:
                statistical_lines.append(
                    f"**{self._award_label(rule_key, rule)}:** "
                    f"{row['stat_errors'].get(rule_key, _('Unavailable'))}"
                )
                continue

            scope_server = progress.get('scope_server')
            state_key = scoped_rule_state_key(
                rule_key, progress['campaign']['id'], scope_server
            )
            state = row['states'].get(state_key)
            state_label = (
                state['state'].replace('_', ' ').title()
                if state else _('Not registered')
            )
            metrics = cast(CampaignMetrics, progress['metrics'])
            if rule_key == 'air_force_cross':
                minimum_hours = int(rule.get('minimum_flight_hours', 1000))
                kd_ratio_over = float(rule.get('kd_ratio_over', 50))
                detail = (
                    f"{metrics.flight_hours:,.1f}/{minimum_hours:,}h; "
                    f"K/D {metrics.kd_ratio:,.2f} (>{kd_ratio_over:g})"
                )
            elif rule_key == 'aerial_achievement':
                required_kills = int(rule.get('air_kills', 50))
                detail = f"{metrics.air_kills:,}/{required_kills:,} A/A kills"
            elif rule_key == 'air_commendation':
                per_award = int(rule.get('rescues_per_award', 100))
                next_cycle = int(state['cycle_number']) if state else 1
                detail = (
                    f"{metrics.rescues:,} pilots rescued/captured; "
                    f"next at {next_cycle * per_award:,}"
                )
            elif rule_key == 'airmans_medal':
                hours_per_award = int(rule.get('hours_per_award', 150))
                next_cycle = int(state['cycle_number']) if state else 1
                detail = (
                    f"{metrics.cargo_hours:,.1f} cargo hours; "
                    f"next at {next_cycle * hours_per_award:,}h"
                )
            else:
                hours_per_award = int(rule.get('hours_per_award', 500))
                next_cycle = int(state['cycle_number']) if state else 1
                detail = (
                    f"{metrics.flight_hours:,.1f} flight hours; "
                    f"next at {next_cycle * hours_per_award:,}h"
                )
            statistical_lines.append(
                f"**{self._award_label(rule_key, rule)} "
                f"({'Server: ' + scope_server if scope_server else 'Campaign'}):** "
                f"{detail} — {state_label}"
            )

        if statistical_lines:
            embed.add_field(
                name=_("Statistical awards"),
                value='\n'.join(statistical_lines),
                inline=False,
            )

        if row['hardcore_streak'] is not None:
            hardcore_lines = [
                _("Server: **{}**").format(
                    row.get('hardcore_server', ', '.join(self.hardcore_server_selectors()))
                ),
                _("Current qualifying streak: **{} sessions**").format(
                    row['hardcore_streak']
                ),
            ]
            for rule_key, rule in self.hardcore_rules():
                rule_state = row['states'].get(rule_key)
                state_label = (rule_state['state'].replace('_', ' ').title()
                               if rule_state else _('Not registered'))
                hardcore_lines.append(
                    f"**{self._award_label(rule_key, rule)} "
                    f"({rule.get('sessions')}):** {state_label}"
                )
            embed.add_field(
                name=_("Hardcore milestones"),
                value='\n'.join(hardcore_lines),
                inline=False,
            )
        elif row['hardcore_error']:
            embed.add_field(
                name=_("Hardcore milestones"),
                value=_("Unavailable: {}").format(row['hardcore_error']),
                inline=False,
            )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @awardautomation.command(name="scan", description=_("Run the automatic-award check now"))
    @app_commands.guild_only()
    @utils.app_has_role('DCS Admin')
    @app_commands.describe(user=_("Optional pilot; leave empty to scan everyone"))
    async def automation_scan(
        self,
        interaction: discord.Interaction,
        user: discord.Member | None = None,
    ):
        await interaction.response.defer(ephemeral=True)
        ucid = None
        if user:
            ucid = await self.bot.get_ucid_by_member(user)
            if not ucid:
                await interaction.followup.send(
                    _("User {} is not linked to DCS.").format(user.display_name), ephemeral=True
                )
                return
        results = await self.scan(ucid)
        awarded = sum(result.action == CycleAction.AWARD for result in results)
        reset = sum(result.action == CycleAction.RESET for result in results)
        baselined = sum(result.action == CycleAction.BASELINE_LOCK for result in results)
        errors = [result.detail for result in results if result.detail]
        message = _(
            "Processed {processed} award check(s): {awarded} awarded, {reset} reset, "
            "{baselined} baselined."
        ).format(
            processed=len(results), awarded=awarded, reset=reset, baselined=baselined
        )
        if errors:
            message += _("\nWarnings: {}").format('; '.join(errors[:5]))
        await interaction.followup.send(message, ephemeral=True)


async def setup(bot: DCSServerBot):
    for plugin in ('mission', 'creditsystem', 'logbook'):
        if plugin not in bot.plugins:
            raise PluginRequiredError(plugin)
    await bot.add_cog(AwardAutomation(bot))
