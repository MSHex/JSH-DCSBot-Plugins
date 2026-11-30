import asyncio
import discord
import time
import uuid

from core import Plugin, Group, utils, Server, Status, Player
from discord import app_commands
from services.bot import DCSServerBot
from typing import Optional

from .domain import (COMMANDER_SLOTS, DeleteById, DeleteThisMarker, ImportSummary, IntelUpsert,
                     ParseError, is_commander_slot, parse_marker_command)
from .listener import BridgeEventListener
from .store import (AlreadyDone, BridgeStore, Created, Deleted, Denied, NotFound, Updated)

RUNNING = [Status.RUNNING, Status.PAUSED]

#: The original clamp, kept. Below three seconds the bot spends its time asking
#: a question whose answer is almost always "nothing"; above a minute players
#: assume their marker command failed and type it again.
POLL_MIN, POLL_MAX = 3, 60
#: How often reports placed on the website are checked for threat rings.
WEB_RINGS_DEFAULT, WEB_RINGS_MIN = 15, 5
DEFAULT_ADMIN_ROLES = ['DCS Admin', 'GameMaster']


class BattlegroundBridge(Plugin[BridgeEventListener]):

    def __init__(self, bot: DCSServerBot, eventlistener=None):
        super().__init__(bot, eventlistener)
        self.pending: dict[str, asyncio.Future] = {}
        self.store = BridgeStore(self.apool, self.log)
        self.poll_tasks: dict[str, asyncio.Task] = {}
        #: server name -> last ImportSummary, for /bgbridge status
        self.last_import: dict[str, ImportSummary] = {}
        self.tokens: dict[str, str] = {}
        self.web_rings_task: Optional[asyncio.Task] = None
        self.web_rings_due: dict[str, float] = {}

    async def cog_load(self) -> None:
        await super().cog_load()
        self.web_rings_task = asyncio.create_task(self.web_rings_loop())

    async def cog_unload(self) -> None:
        for task in self.poll_tasks.values():
            task.cancel()
        if self.web_rings_task:
            self.web_rings_task.cancel()
        await super().cog_unload()

    # ------------------------------------------------------- website rings

    def web_rings_seconds(self, server: Server) -> Optional[int]:
        """Seconds between website-ring checks, or None when they are off."""
        rings = self.get_config(server).get('threat_rings') or {}
        if not rings.get('enabled', False) or not rings.get('website_reports', True):
            return None
        return max(WEB_RINGS_MIN, int(rings.get('website_seconds', WEB_RINGS_DEFAULT)
                                      or WEB_RINGS_DEFAULT))

    async def sync_web_rings(self, server: Server) -> tuple[int, int, int]:
        added, changed, removed = await self.store.sync_web_rings(
            server.name, self.get_config(server).get('threat_rings'))
        if added or changed or removed:
            self.detail(server, f"BattlegroundBridge: website rings on {server.name}: "
                                f"{added} added, {changed} changed, {removed} removed")
        return added, changed, removed

    async def web_rings_loop(self) -> None:
        """
        Rings around reports placed on the website. DCSBattleground tells the
        bridge nothing, so the map is checked: per server, every
        threat_rings.website_seconds. Only the database is involved, so this
        runs whether or not DCS is up.
        """
        while True:
            await asyncio.sleep(WEB_RINGS_MIN)
            for server in list(self.bot.servers.values()):
                try:
                    if not self.enabled(server):
                        continue
                    every = self.web_rings_seconds(server)
                    if every is None or time.monotonic() < self.web_rings_due.get(server.name, 0):
                        continue
                    self.web_rings_due[server.name] = time.monotonic() + every
                    await self.sync_web_rings(server)
                except asyncio.CancelledError:
                    raise
                except Exception as ex:
                    self.log.warning(f"BattlegroundBridge: website rings on {server.name} "
                                     f"failed: {ex}")

    # ------------------------------------------------------------- config

    def enabled(self, server: Server) -> bool:
        """
        Off unless the instance section turns it on AND the server is in that
        section's allowlist.

        Two gates rather than one because a website display alias is not
        necessarily the DCS server name, and the consequence of getting it wrong
        is writing one server's intel onto another's map.
        """
        config = self.get_config(server)
        if not config.get('enabled', False):
            return False
        allowed = config.get('server_names') or []
        return server.name in allowed if allowed else False

    def poll_seconds(self, server: Server) -> int:
        value = int(self.get_config(server).get('poll_seconds', 5) or 5)
        return max(POLL_MIN, min(POLL_MAX, value))

    def detail(self, server: Server, message: str) -> None:
        """
        A per-item line from an import.

        One mission produces one of these per drawing -- 61 of them on the JSH
        campaign map -- which is exactly what you want the first time you deploy
        and pure noise every time after. They go to DEBUG unless `debug: true`
        says otherwise, so the bot log keeps the one summary line and nothing
        else. The detail is still on `/bgbridge status` either way.
        """
        if self.get_config(server).get('debug', False):
            self.log.info(message)
        else:
            self.log.debug(message)

    def duplicate_settings(self, server: Server) -> dict:
        """replace_duplicates (or 1.9's replace_by_title) and the tolerance, in metres."""
        config = self.get_config(server)
        on = config.get('replace_duplicates', config.get('replace_by_title', True))
        return {'replace_duplicates': bool(on),
                'tolerance_m': float(config.get('duplicate_tolerance_m', 50))}

    def admin_roles(self, server: Server) -> list[str]:
        return self.get_config(server).get('admin_roles', DEFAULT_ADMIN_ROLES)

    def is_admin(self, server: Server, player: Optional[Player], ucid: Optional[str]) -> bool:
        config = self.get_config(server)
        if ucid and ucid in (config.get('admin_ucids') or []):
            return True
        # A linked Discord account with a configured role. An unlinked player is
        # never an administrator here, however their name is spelled in game.
        member = getattr(player, 'member', None) if player else None
        return bool(member and utils.check_roles(self.admin_roles(server), member))

    # -------------------------------------------------- mission round trip

    async def snapshot(self, server: Server, timeout: int = 15) -> dict:
        """
        Ask the mission for settled marker events.

        A fresh candidate token goes out with every request. The mission adopts
        it only if it has none, so a reloaded mission takes the new one while a
        still-running mission keeps the token the bot was already using. The bot
        must never send back the token it remembers from a previous mission --
        that would make a new mission inherit the old one's marker mappings.
        """
        request_id = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[request_id] = future
        try:
            await server.send_to_dcs({"command": "jshBgbSnapshot",
                                      "request_id": request_id,
                                      "token": uuid.uuid4().hex})
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            return {'error': 'no reply from the mission (is the plugin loaded on this node?)'}
        finally:
            self.pending.pop(request_id, None)

    async def ensure_polling(self, server: Server) -> None:
        task = self.poll_tasks.get(server.name)
        if task and not task.done():
            return
        self.poll_tasks[server.name] = asyncio.create_task(self.poll_forever(server))

    async def poll_forever(self, server: Server) -> None:
        while True:
            try:
                await asyncio.sleep(self.poll_seconds(server))
                if server.status not in RUNNING or not self.enabled(server):
                    continue
                await self.poll_once(server)
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                # Never let one bad cycle end the loop; the next one may well
                # succeed, and a dead poller is silent.
                self.log.warning(f"BgBridge: poll failed for {server.name}: {ex}")

    async def poll_once(self, server: Server) -> None:
        reply = await self.snapshot(server)
        if reply.get('error'):
            self.log.debug(f"BgBridge: {server.name}: {reply['error']}")
            return

        token = reply.get('token')
        if not token:
            return
        if reply.get('overflowed'):
            self.log.warning(
                f"BgBridge: {server.name} reported a full marker queue "
                f"({reply.get('pending_total')} pending) -- marker commands were dropped")

        if self.tokens.get(server.name) != token:
            # First sight of this mission session.
            self.tokens[server.name] = token
            await self.store.touch_session(server.name, token, reply.get('mission_name'))

        acknowledged = []
        for raw in reply.get('events') or []:
            try:
                if await self.handle_event(server, token, raw, reply.get('input_max')):
                    acknowledged.append({'marker': int(raw['marker']),
                                         'sequence': int(raw['sequence'])})
            except Exception as ex:
                # Left unacknowledged on purpose, so the next cycle retries it.
                self.log.warning(f"BgBridge: marker {raw.get('marker')} failed: {ex}")

        if acknowledged:
            await server.send_to_dcs({"command": "jshBgbAck", "token": token,
                                      "acknowledged": acknowledged})

        hours = int(self.get_config(server).get('intel_expiry_hours', 0) or 0)
        if hours > 0:
            expired = await self.store.expire_intel(server.name, hours)
            if expired:
                self.log.info(f"BgBridge: {server.name}: expired {len(expired)} reports")

    # ----------------------------------------------------- event handling

    async def handle_event(self, server: Server, token: str, raw: dict,
                           input_max: Optional[int]) -> bool:
        """
        Process one marker event. True means "committed -- stop sending it".

        False leaves it pending for the next cycle, which is what a database
        failure gets. A command that is simply not ours, or is rejected, returns
        True: retrying it forever would achieve nothing.
        """
        prefix = self.bot.node.config.get('chat_command_prefix', '-')
        text = raw.get('text') or ''
        command = parse_marker_command(text, prefix)
        if command is None:
            return True

        player = self.resolve_player(server, raw) or self.resolve_commander(server, raw)

        if isinstance(command, ParseError):
            await self.notify(player, f"Intel: {command.reason}")
            return True

        if input_max and int(raw.get('length') or 0) > int(input_max):
            await self.notify(player, f"Intel: that command is too long to send to the bot.")
            return True

        # Identity is required for anything that mutates. The marker's text is
        # not evidence of who wrote it, and GM/spectator marker events routinely
        # arrive with no usable initiator.
        if not player:
            await self.log_unidentified(server, raw, text)
            return True

        ucid, name = player.ucid, player.name
        admin = self.is_admin(server, player, ucid)
        marker_id = int(raw['marker'])
        sequence = int(raw['sequence'])

        if isinstance(command, DeleteById):
            outcome = await self.store.delete_by_id(server.name, command.intel_id, ucid,
                                                    name, admin)
            await self.notify(player, self.describe(outcome, command.intel_id))
            return True

        if isinstance(command, DeleteThisMarker):
            outcome = await self.store.delete_by_marker(server.name, token, marker_id,
                                                       sequence, ucid, name, admin)
            await self.notify(player, self.describe(outcome))
            return True

        if isinstance(command, IntelUpsert):
            if raw.get('lat') is None or not raw.get('mgrs'):
                await self.notify(player, "Intel: I could not work out that marker's position.")
                return True
            outcome = await self.store.upsert_intel(
                server.name, token, marker_id, sequence,
                title=command.title, description=command.description,
                mgrs=raw['mgrs'], lat=float(raw['lat']), lon=float(raw['lon']),
                ucid=ucid, player_name=name,
                rings=self.get_config(server).get('threat_rings'),
                **self.duplicate_settings(server))
            await self.notify(player, self.describe(outcome))
            return True

        return True

    def resolve_player(self, server: Server, raw: dict) -> Optional[Player]:
        """
        Match the event's initiator to exactly one active player.

        Both the player name and the unit name must match, and the match must be
        unique. Two pilots sharing a display name is unusual but possible, and
        the failure it would cause -- one of them able to delete the other's
        reports -- is bad enough to justify refusing rather than picking.
        """
        name, unit = raw.get('player_name'), raw.get('unit_name')
        if not name or not unit:
            return None
        matches = [player for player in server.get_active_players()
                   if player.name == name and player.unit_name == unit]
        return matches[0] if len(matches) == 1 else None

    def resolve_commander(self, server: Server, raw: dict) -> Optional[Player]:
        """
        Fall back to the one commander on this coalition.

        DCS attaches no initiator to a mark placed from a slot with no
        controllable unit -- Tactical Commander, Game Master, instructor,
        spectator -- so resolve_player() has nothing to match on and these
        reports were simply refused. That is most of what a GM does.

        The bot knows what resolve_player() cannot: who is connected and what
        slot each of them occupies. When exactly ONE player on the marker's
        coalition is sitting in such a slot, they are the only person who could
        have placed it from one, so attributing it to them is sound rather than
        a guess.

        When two are, it IS a guess, and the wrong one would file a report under
        someone else's name and let them delete it -- so it refuses, as before.
        Pilots in aircraft are never candidates: a mark from an aircraft carries
        its initiator and never reaches here.
        """
        side = raw.get('coalition')
        try:
            side = int(side)
        except (TypeError, ValueError):
            return None
        if side not in (1, 2):  # neutral marks belong to nobody
            return None
        configured = self.get_config(server).get('commander_slots')
        slots = frozenset(s.lower() for s in configured) if configured else COMMANDER_SLOTS
        candidates = []
        for candidate in server.get_active_players():
            if not getattr(candidate, 'ucid', None):
                continue
            # Player.side is a Side enum (RED = 1, BLUE = 2), matching DCS's
            # own coalition numbering, but be tolerant of a bare int.
            their_side = getattr(candidate, 'side', None)
            their_side = getattr(their_side, 'value', their_side)
            if their_side != side:
                continue
            if is_commander_slot(getattr(candidate, 'unit_type', None),
                                 getattr(candidate, 'slot', None), slots):
                candidates.append(candidate)
        if len(candidates) == 1:
            self.log.debug(f"BgBridge: attributing an uninitiated marker on {server.name} "
                           f"to {candidates[0].name}, the only commander on coalition {side}")
            return candidates[0]
        return None

    async def log_unidentified(self, server: Server, raw: dict, text: str) -> None:
        prefix = self.bot.node.config.get('chat_command_prefix', '-')
        self.log.info(
            f"BgBridge: {server.name}: ignoring marker {raw.get('marker')} -- no identifiable "
            f"player (name={raw.get('player_name')!r} unit={raw.get('unit_name')!r}). "
            f"GM and spectator marker events often arrive this way; the player can use "
            f"'{prefix}intel delete <id>' in chat, or an admin can use /bgbridge delete.")

    @staticmethod
    async def notify(player: Optional[Player], message: str) -> None:
        if player:
            try:
                await player.sendChatMessage(message)
            except Exception:
                pass

    def describe(self, outcome, requested_id: Optional[int] = None) -> str:
        if isinstance(outcome, Created):
            return (f"Intel #{outcome.intel_id} submitted. Edit the marker to move or "
                    f"retitle it; it stays on the map if you remove the marker.")
        if isinstance(outcome, Updated):
            return f"Intel #{outcome.intel_id} updated."
        if isinstance(outcome, Deleted):
            return f"Intel #{outcome.intel_id} deleted."
        if isinstance(outcome, Denied):
            owner = outcome.owner_name or 'another pilot'
            return f"That report belongs to {owner}; only they or an admin can change it."
        if isinstance(outcome, NotFound):
            target = requested_id or outcome.intel_id
            return (f"No intel #{target} on this server. IDs are per server, and drawings "
                    f"and website entries cannot be deleted this way.")
        if isinstance(outcome, AlreadyDone):
            return "Nothing to do -- that report has already been handled."
        return "Unexpected result; check the bot log."

    # -------------------------------------------------------- drawings

    async def on_new_mission(self, server: Server) -> None:
        """
        Establish the new mission's token first, then import.

        Importing before the token is known would file this mission's drawings
        against the session that just ended, which is the "snapshot from the
        previous mission" trap.
        """
        await asyncio.sleep(15)
        await self.ensure_polling(server)
        reply = await self.snapshot(server)
        token = reply.get('token')
        if not token:
            self.log.warning(f"BgBridge: {server.name}: no mission token after load; "
                             f"skipping the drawing import this mission")
            return
        self.tokens[server.name] = token
        await self.store.touch_session(server.name, token, reply.get('mission_name'))

        config = self.get_config(server)
        if not config.get('retain_intel_on_mission_change', True):
            cleared = await self.store.clear_intel(server.name)
            if cleared:
                self.log.info(f"BgBridge: {server.name}: cleared {cleared} reports "
                              f"(retain_intel_on_mission_change is false)")
        if config.get('import_drawings', True):
            await self.import_drawings(server, token)

    async def import_drawings(self, server: Server, token: str) -> ImportSummary:
        config = self.get_config(server)
        layers = config.get('drawing_layers') or ['Common']
        result = await server.send_to_dcs_sync({"command": "getMissionDrawings"}, timeout=60)
        if result.get('error'):
            self.log.warning(f"BgBridge: {server.name}: {result['error']}")
            return ImportSummary()
        summary = await self.store.replace_drawings(
            server.name, token, _clean(result.get('drawings') or {}), layers,
            author_name='Mission', side='blue',
            rings=config.get('threat_rings'),
            unlabelled_pattern=config.get('unlabelled_pattern'),
            **self.duplicate_settings(server))
        self.last_import[server.name] = summary
        self.log.info(f"BgBridge: {server.name}: drawings -- {summary.describe()}")
        for note in summary.skipped:
            self.detail(server, f"BgBridge: {server.name}: skipped {note}")
        for note in summary.approximated:
            self.detail(server, f"BgBridge: {server.name}: approximated {note}")
        return summary

    # -------------------------------------------------------- commands

    bgbridge = Group(name="bgbridge", description="Battleground bridge")

    @bgbridge.command(description='Reimport mission drawings and redraw every threat ring')
    @app_commands.guild_only()
    @utils.app_has_roles(DEFAULT_ADMIN_ROLES)
    async def refresh(self, interaction: discord.Interaction,
                      server: app_commands.Transform[Server, utils.ServerTransformer(
                          status=RUNNING)]):
        await interaction.response.defer(ephemeral=True)
        if not self.enabled(server):
            await interaction.followup.send(
                f"The bridge is not enabled for {server.name}.", ephemeral=True)
            return
        token = self.tokens.get(server.name)
        if not token:
            reply = await self.snapshot(server)
            token = reply.get('token')
            if not token:
                await interaction.followup.send(
                    "No mission token yet -- the plugin's Lua may not be loaded on that node.",
                    ephemeral=True)
                return
            self.tokens[server.name] = token
        summary = await self.import_drawings(server, token)
        # Player reports keep their place; only their rings are redrawn, to
        # the current threat_rings settings.
        checked = await self.store.resync_intel_rings(
            server.name, self.get_config(server).get('threat_rings'))
        web = ''
        if self.web_rings_seconds(server) is not None:
            added, changed, removed = await self.sync_web_rings(server)
            web = (f"Website reports: {added} ring(s) added, {changed} changed, "
                   f"{removed} removed.\n")
        detail = (f"Drawings on {server.name}: {summary.describe()}.\n"
                  f"Threat rings re-checked on {checked} player report(s).\n"
                  f"{web}"
                  f"Removals show on an already-open map after a page reload.")
        if summary.skipped:
            detail += "\nSkipped:\n" + '\n'.join(f"- {note}" for note in summary.skipped[:10])
        await interaction.followup.send(detail[:1900], ephemeral=True)

    @bgbridge.command(description='Delete a bridge-created intel report by ID')
    @app_commands.guild_only()
    @utils.app_has_roles(DEFAULT_ADMIN_ROLES)
    async def delete(self, interaction: discord.Interaction,
                     server: app_commands.Transform[Server, utils.ServerTransformer],
                     intel_id: int):
        await interaction.response.defer(ephemeral=True)
        outcome = await self.store.delete_by_id(
            server.name, intel_id, ucid=None,
            player_name=interaction.user.display_name, is_admin=True)
        await interaction.followup.send(self.describe(outcome, intel_id), ephemeral=True)

    @bgbridge.command(description='Show bridge status and the last drawing import')
    @app_commands.guild_only()
    @utils.app_has_roles(DEFAULT_ADMIN_ROLES)
    async def status(self, interaction: discord.Interaction,
                     server: app_commands.Transform[Server, utils.ServerTransformer]):
        await interaction.response.defer(ephemeral=True)
        config = self.get_config(server)
        embed = discord.Embed(title="Battleground bridge", colour=discord.Colour.blue())
        embed.add_field(name="Server", value=server.name, inline=False)
        embed.add_field(name="Enabled", value='yes' if self.enabled(server) else 'no')
        embed.add_field(name="Poll", value=f"{self.poll_seconds(server)}s")
        embed.add_field(name="Mission token",
                        value=f"`{self.tokens.get(server.name, 'none yet')[:12]}`")
        embed.add_field(name="Retain intel across missions",
                        value=str(config.get('retain_intel_on_mission_change', True)))
        expiry = int(config.get('intel_expiry_hours', 0) or 0)
        embed.add_field(name="Expiry", value=f"{expiry}h" if expiry else 'disabled')
        summary = self.last_import.get(server.name)
        embed.add_field(name="Last drawing import",
                        value=summary.describe() if summary else 'none this session', inline=False)
        if summary and summary.skipped:
            embed.add_field(name="Skipped",
                            value='\n'.join(f"- {note}" for note in summary.skipped[:5])[:1000],
                            inline=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    # -------------------------------------------------- shared with chat

    async def delete_for_player(self, server: Server, player: Player, intel_id: int) -> str:
        outcome = await self.store.delete_by_id(
            server.name, intel_id, player.ucid, player.name,
            self.is_admin(server, player, player.ucid))
        return self.describe(outcome, intel_id)


def _clean(drawings: dict) -> dict:
    """
    The mission plugin encodes Lua nil as an empty table, so `{}` arrives where
    a value is absent. Left alone, `radius = {}` would reach float() and raise.
    """
    def convert(value):
        if isinstance(value, dict):
            return None if not value else {k: convert(v) for k, v in value.items()}
        if isinstance(value, list):
            return [convert(item) for item in value]
        return value

    return {layer: [convert(drawing) or {} for drawing in (items or [])]
            for layer, items in drawings.items()}


async def setup(bot: DCSServerBot):
    await bot.add_cog(BattlegroundBridge(bot, BridgeEventListener))
