# Plugin "JSH Ranks"

Makes a Foothold mission enforce the Discord rank ladder from
`creditsystem.yaml` instead of its own in-mission rank credits. A pilot who is
a Major on Discord is a Major in the shop.

## How it works

Foothold funnels every rank gate through one function,
`BattleCommander:getPlayerRank(playerName)` — shop items, tanker control,
carrier navigation and the F10 menus all call it, directly or through
`_getGroupRank`. The mission-side script wraps that function and answers from a
table the bot pushes in. Everything downstream follows, with no other Foothold
change.

A pilot the bot has not sent falls through to Foothold's own answer, so an
unknown player is never worse off than before.

### When ranks are sent

Three triggers, not one. The bot pushes on **connect** (`onPlayerStart`) and on
**slot change** (`onPlayerChangeSlot`), both after a two-second settle so the
player row is readable, and then every `refresh_minutes` as a backstop. The
interval exists only for the case events cannot catch: a pilot earning a
promotion mid-flight, without connecting or changing slot.

Each push **merges** into the mission's table rather than replacing it. A push
only carries the pilots the bot can see at that moment, and replacing wholesale
meant any push that omitted someone still flying — a gap in the player list, a
slot transition — dropped their rank until the next one, up to
`refresh_minutes` away. In game that is indistinguishable from the plugin having
failed: the pilot is just told their rank is insufficient. An empty push is
ignored outright, since it only means the server is empty. An entry left behind
for a pilot who has gone costs nothing: it is overwritten when they return.

Since Foothold 5.3.0 `getPlayerRank` takes and returns a second value, the
pilot's career record, which newer callers thread back in to avoid re-reading
it. The wrapper always calls through and passes that record back with our
level, so Foothold's own bookkeeping is unaffected. `getPlayerRank` never
creates a record, so calling through is a read.

The wrapper is tagged and re-checked on every push rather than latched behind a
flag. Foothold assigns its rank methods when `zoneCommanderv2.lua` loads, so in
practice ours goes on top and stays — but if anything ever replaced the
function, a flag would leave the plugin silently detached for the rest of the
mission with nothing in the log to say so.

The ladder itself comes from `rankstatus`, which is what `/pilot status` uses.
There is deliberately no second implementation here: a parallel calculation
would drift from the Discord roles the moment anyone edited the achievements.

## Support Store rank gates (dynamic campaign)

The dynamic campaign's F10 **Support Store** (the Token Economy script,
`TOKEN_STORE`) sells recon, drones, artillery, FOBs and cruise missiles from a
shared token bank with no rank check. With `support_store` on, a pilot below an
item's rank is told what it needs and **keeps the tokens**:

> Request Artillery requires Second Lieutenant (O-1) or higher.

`lua/support_store.lua` wraps `TOKEN_STORE.PurchaseSupport`, the one function
every store button calls, and the bot pushes each pilot's position on the rank
ladder with the same pushes that carry Foothold levels (connect, slot change,
every `refresh_minutes`). Requirements are compared on the **full Discord
ladder**, granted ranks included, not on Foothold's `rank_map` levels, so E-9S
counts as above E-9 and an O-10 can buy everything. The token script is not
modified; the wrapper is re-checked on every push, so it goes on even if the
script loads after the bot's injection. With `label_menu` the buttons show the
rank code: `Request Artillery (O-1) [5 Tokens]`.

```yaml
your-dynamic-campaign-instance:
  enabled: true
  foothold: false            # no Foothold there: skip the Foothold hook
  support_store:
    enabled: true
    requirements:            # item name exactly as in TOKEN_STORE.SupportStore
      Request Recon: E-5
      Request Drone: E-9
      Request Artillery: O-1
      Request GMLRS: O-2
      Request ATACMS: O-2
      Request Repair/Resupply: O-3
      Request FOB: O-3
      Request 2 crates: O-4
      Request Cruise Missile: O-5
```

`dcs.log` shows `[jsh_ranks] support store: attached to TOKEN_STORE`, and one
`refused …` line per refusal. A requirement that matches no rank is logged by
the bot and left ungated. A pilot the bot has not pushed yet is refused with
"try again in a minute" rather than let through.

The table's other rules (per-event limits, spawn locations) belong to the
store's own scripting; this gate only checks rank.

## Requirements

- `rankstatus` installed (the rank ladder is imported from it)
- CreditSystem, with `achievements:` configured — that list *is* the ladder
- A running campaign; credits and playtime are both campaign-scoped
- **`RankingSystem = true` in `Foothold_Config.lua`.** With it false Foothold
  applies no rank gates at all and these levels govern nothing.

## Installation

1. Copy this folder into `<bot>/plugins/jsh_ranks/`.
2. Copy `config/jsh_ranks.yaml` into `<bot>/config/plugins/`.
3. Add `jsh_ranks` to `opt_plugins` in `config/main.yaml`.
4. Set `enabled: true` under the instance name of each Foothold server.
5. Restart the bot, then restart the DCS servers.

`dcs.log` should show `[jsh_ranks] loaded`, then `attached to BattleCommander`
and `received N rank(s)`.

## If ranks are not being enforced

The log distinguishes the three ways this fails, which otherwise all look
identical in game — pilots stuck at `default_level`, unable to buy anything
above it.

| What `dcs.log` shows | What it means |
| --- | --- |
| no `attached to BattleCommander` | The hook never went on: `BattleCommander` did not exist when the script ran. Check `[jsh_ranks] loaded` appears at all, and that the bot was restarted before DCS. |
| `received 0 rank(s)` | The bot pushed nothing — nobody was on the server, or no campaign is running. |
| `no rank pushed for <pilot>` | The hook is working and being consulted, but that pilot had no level in the push. Look in the bot log for `no rank_map entry for ...`: the ladder isn't mapping. |
| `<pilot>: level N (Foothold would have said M)` | Working as intended. If N is still too low for the shop, the problem is `rank_map` or the pilot's credits, not the hook. |

Each pilot is logged once per mission, on the first lookup, so these lines
don't accumulate on every menu refresh.

## Configuration

| Key | Meaning |
| --- | --- |
| `enabled` | Off by default. Turn it on per instance — only Foothold servers want it. |
| `refresh_minutes` | How often to re-send ranks while people fly. Credits and playtime both move during a session, so a pilot can be promoted mid-flight. 0 updates only on connect and slot change. |
| `default_level` | Used for a pilot with no rank yet, and for any rank missing from `rank_map`. |
| `rank_map` | Maps the Discord ladder onto Foothold's rank numbers. Keys are the achievement's `role`, exactly as written in `creditsystem.yaml`. See **Matching the two ladders** below. |
| `level_names` | Optional. Names shown where Foothold would print its own rank name. Several Discord ranks share a level, so these name the band, not the pilot's exact rank. |

An unmapped rank logs a warning and falls back to `default_level` rather than
locking anyone out of the shop. If you edit the achievements list, check
`rank_map` still covers every `role`.

## Matching the two ladders

**Foothold has 20 ranks**, Recruit (1) to General of the Air Force (20) — see
`rankNames` and `rankThresholds` in `zoneCommanderv2.lua`. Earlier versions of
this README said it stopped at 7; that was wrong, and a `rank_map` built on it
leaves the top items permanently unbuyable.

Twelve of Foothold's ranks share a name with a Discord rank, so the shipped
`rank_map` matches by name. That matters because Foothold prints its **own**
names in shop messages via `getRankName`, so a pilot mapped to 12 is told
"Captain" and it agrees with their Discord role. The only mismatch is Command
Chief Master Sergeant, which Foothold has no equivalent for; it shares level 9,
because giving it its own level would shift all six officer ranks up one and
make every displayed name wrong.

### Check what your map requires

Two tables set the gates, and they differ per map:

| Table | File | Range |
| --- | --- | --- |
| `ShopRankRequirements` | `Foothold Config.lua` | 1–10 on current versions |
| `CTLDPrices[...].reqRank` | `Foothold CTLD.lua` | 1–3 |

**If your highest mapped level is below a table's highest requirement, those
items can never be bought by anyone.** On Syria 5.2.0 that was `zpat` and
`zhimars` (8), `gslot` (9) and `cruisemsl` (10) — four items dead behind a
`rank_map` that stopped at 7, with no error anywhere to say so.

Worth knowing the reverse too: since nothing gates above 10, every rank above
Second Lieutenant unlocks nothing new. If you want senior officers to keep
earning access, raise some `ShopRankRequirements` values into the 11–20 range.

## Commands (DCS Admin / GameMaster)

| Command | Description |
| --- | --- |
| `/ranks show server` | The rank, level and origin for each player on that server |
| `/ranks refresh server` | Re-inject the hook and re-send every rank now |
| `/ranks grant user rank [reason]` | Assign a rank by hand |
| `/ranks revoke user` | Remove a manually assigned rank |
| `/ranks grants` | List every manually assigned rank |
| `/rankup-ping on\|off` | Anyone: Turn the ping on your own rank-up announcements off (or back on). The card is still posted and names you; it just doesn't notify you. Every card says so in its footer unless `promotions.ping_hint: false`. |
| `/ranks sync` | Re-apply the Discord role for every granted rank |
| `/ranks decay [apply]` | List rank roles inactivity decay has taken away; `apply:True` lowers them |

## Granting a rank by hand

The ladder in `creditsystem.yaml` is earned — credits and playtime decide it —
so there was no way to give someone a rank that should not depend on either.
Moderator and admin ranks are the case that matters: they are a position, not
an achievement.

### Granted-only ranks

Define them under `granted_ranks` in `jsh_ranks.yaml`, and **leave them
commented out of `creditsystem.yaml`'s `achievements`**:

```yaml
granted_ranks:
  General (O-10):
    role: General (O-10)        # the Discord role; a name or a numeric ID
    level: 19                   # the Foothold rank number
    badge:                      # what /pilot status shows as its thumbnail
      name: General (O-10)
      img: https://upload.wikimedia.org/.../US_Air-force_O10_class_b.svg.png
  Founder: 20                   # shorthand: role named after the rank, no badge
```

`badge` is the same shape `creditsystem.yaml` uses, so a rank you commented out
of `achievements` keeps its artwork by pasting the block across unchanged.
`name` defaults to the rank, so in practice only `img` is needed.

Being absent from `achievements` is precisely what makes these safe for this
plugin to own. CreditSystem's `process_achievements` walks
`config['achievements']` and only ever calls `manage_role` with a role named by
one of those entries — so a role that is not on that list is never added or
removed by it. There is nothing to fight over. Put one back under
`achievements` and CreditSystem will start stripping it from anyone who has not
earned it.

`/ranks grant` assigns the Discord role as well as the in-mission rank, and
`/ranks revoke` removes it. The bot needs **Manage Roles**, and its own role
must sit **above** these roles in Server Settings → Roles; the command tells
you when that is what went wrong rather than failing silently.

Discord colours a member by their highest-positioned role, so put these above
the ladder roles if the moderator rank should be the one that shows.

### Ladder ranks

A rung of the earned ladder can also be granted, which pins the in-mission rank
regardless of credits or hours. Its **Discord role is deliberately left alone**
— that role belongs to CreditSystem, which recomputes it from credits and
playtime and would strip anything added here on its next pass, producing a role
that flickers. For a moderator rank, use `granted_ranks` instead.

`user` accepts either a Discord member or a DCS player, and the autocomplete
offers both. **Whichever you pick, both identifiers are stored when both are
known**, because they fail in opposite directions:

- the **UCID** survives a Discord account being unlinked, relinked or left
  behind;
- the **Discord ID** follows the person onto a second DCS install, and can be
  written before they have ever connected — which a UCID cannot.

One row per pilot: granting again replaces the earlier grant rather than
stacking. If a pilot somehow holds both forms, the UCID one wins, being the
more specific of the two.

`rank` must be a granted-only rank or a name from the ladder, and the command
refuses anything else — an unrecognised name would fall through `rank_map` and
quietly leave the pilot on `default_level` instead of granting anything. For a
ladder rank it also warns when `rank_map` has no line for it on a server where
the plugin is enabled, which is the same failure one step later. A granted-only
rank carries its own `level` and needs no `rank_map` entry.

`/ranks sync` re-applies every granted rank's Discord role. Worth running when
roles drift in ways a grant cannot see: someone leaves and rejoins and loses
every role, a role is deleted and recreated, a grant was written by Discord ID
before that person had linked, or the bot lacked permission at the time and the
rank was recorded without the role.

A grant **wins outright** over the earned rank, so it pins a rank down as well
as up — and it freezes that pilot's progression until it is revoked.
`/ranks show` marks a granted rank for that reason. The grant takes effect on
the pilot's next slot change, or immediately with `/ranks refresh`.

Grants live in `jsh_rank_grants` and are not tied to a campaign or a server, so
they survive a campaign reset — unlike the credits and playtime the earned
ladder is read from.

## `cbuy:` — buying from a commander slot

Foothold's own `buy:` marker **cannot** work from a Tactical Commander or Game
Master slot, and that is a DCS limitation rather than a Foothold bug. DCS
attaches no initiator to a mark placed from a slot with no controllable unit,
so `zoneCommanderv2.lua` leaves the rank at `0` and refuses every gated item.
Mission-side Lua cannot identify such a player either —
`coalition.getPlayers()` returns units, and a commander has none.

The bot can, because it knows who is connected and in which slot. It pushes the
commanding level per coalition on every refresh, and the injected mission script
authorises `cbuy:` against that before calling Foothold's own `buyShopItem`,
which has no rank check of its own.

From a commander slot, place a marker reading:

```
cbuy: zhawk
```

using the same item ids as Foothold's `buy:`. **Place the marker on the zone
you are buying for** — zone-targeted items (`zsam`, `zhawk`, `supplies`) take
their target from where the marker sits, exactly as Foothold's own `buy:`
does. A marker placed outside any zone gets Foothold's *"choose a zone from
shop menu"*.

The marker is removed once handled and the result is announced to the
coalition.

**Nothing in Foothold is modified**, so a Foothold update cannot undo it. The
cost is that this leans on Foothold's internals — `_G.bc`,
`bc.shops[coalition][id].reqRank` and the `buyShopItem` signature. If a future
Foothold renames those, `cbuy` stops working and says so in `dcs.log`, which is
a better failure than a patched file silently reverting on update and nobody
noticing until someone cannot buy a Patriot.

`cbuy:` rather than `buy:` is deliberate: Foothold's handler still fires on
`buy:` and would print *"insufficient rank"* beside a successful purchase, and
its handler cannot be stopped without editing it. Foothold matches nothing on
`cbuy:`, so only this code answers.

The **highest-ranked** commander on a coalition sets the level. Unlike
attributing an intel report, two commanders is not a reason to refuse — nobody's
name goes on a purchase, and refusing while two admins are on the map is the
failure this exists to remove.

Requires `RankingSystem = true` in `Foothold_Config.lua`. With it `false`,
Foothold applies no gates at all and `cbuy` simply buys.

## What this does not change

Foothold's own rank credits keep accruing underneath, and
`RankLoseWhenKilled` still subtracts them on death. They are simply no longer
what the gates consult. If you want deaths to cost campaign credits instead,
that belongs in `jsh_credits`, not here.

**A granted LADDER rank does not assign the Discord role.** CreditSystem owns
the roles named in `achievements` and recomputes them from credits and
playtime, so a role granted here would be stripped on its next pass. Granting
a ladder rank governs the rank inside the mission and what `/ranks show`
reports; its Discord role stays with CreditSystem.

Granted-**only** ranks are different: they are absent from `achievements`, so
CreditSystem never touches them and this plugin assigns their roles itself.
That is the whole reason to define a moderator rank under `granted_ranks`
rather than as a ladder rung nobody can reach.

## `/pilot status`

`rankstatus` 1.5 and later shows a granted rank as the pilot's current rank,
with its `badge.img` as the embed thumbnail:

```
🎖️ Current Rank          💳 Available Credits     ⏱️ Campaign Flight Time
General (O-10)           17,577                   313h 2m

📈 Promotion Progress
🏆 Admin — outside the campaign ladder.
```

**A granted rank replaces the earned one outright.** It is a position rather
than a milestone, so there is nothing left to progress toward: no target rank,
no credits or hours remaining, and the earned rung underneath is not shown at
all. It reads the way the top of the ladder reads.

### Wording

Each granted rank carries a short `status:` label — `Admin`, `Staff`,
`Moderator` — and one format string wraps them all:

```yaml
granted_status_format: '🏆 {status} — outside the campaign ladder.'
default_granted_status: Granted rank
```

`{status}` is the rank's own label and `{rank}` its name; both placeholders are
optional, and a format string with neither is used literally. Changing the
phrasing for every rank is a one-line edit; changing it for one rank is its
`status:`. A rank with no `status:` falls back to `default_granted_status`.

A typo in the format string cannot take down `/pilot status`: an unrecognised
placeholder falls back to the bare label.

Credits and flight time are still displayed, because they are facts about the
pilot either way — and they keep accruing, so revoking a grant returns the
pilot to the correct earned rank with no catching up to do.

A granted rank with no `badge.img` falls back to the earned rank's artwork
rather than leaving the embed without a thumbnail.

The lookup lives in `jsh_ranks/grants.py`, which imports nothing from
DCSServerBot, discord or any other plugin. `rankstatus` imports it lazily, at
call time: at module level it would make `rankstatus` fail to load wherever
`jsh_ranks` is absent, and it would tie the two packages into an import cycle,
since `jsh_ranks` already imports `plugins.rankstatus.ranks`. Without
`jsh_ranks` installed, `rankstatus` simply reports no grant and carries on.

## Rank-up announcements and officer roles

Both are configured in `DEFAULT` -- a rank-up is a Discord event, not tied to
one server -- and both are off until configured. See the commented examples
in `config/jsh_ranks.yaml`.

### How a rank-up is seen

CreditSystem promotes a pilot when they disconnect: it adds the new rank's
Discord role, then removes the lower ones. It posts nothing and raises no
event. Discord, though, reports every role change, and because the new role
is ADDED before the old one is removed, that one update shows both ranks.
`jsh_ranks` listens for it (`on_member_update`); the bot's own `mission` and
`userstats` plugins rely on the same Discord member updates.

### `promotions`

The rank-up is posted as an **embedded card**, with the pilot pinged above it:

- the pilot's avatar and name
- **"Promoted to Private First Class · E-3"**
- "@pilot reached **E-3**."
- the rank's **insignia** on the right, taken from its own `badge.img` in
  `creditsystem.yaml`, or in `granted_ranks` for a granted rank. This is the
  same artwork `/pilot status` shows, so nothing needs setting.

```yaml
promotions:
  channel: 123456789012345678
  title: "Promoted to {rank} · {new_code}"       # the default
  description: "{mention} reached **{new_code}**."
  insignia:                                       # optional OVERRIDE per rank
    E-3: "https://example.com/insignia/e3.png"
  colour: "#F1C40F"                               # optional
  footer: "Fly safe, come home."                  # optional
```

- **Placeholders:** `{mention}` `{name}` `{old_rank}` `{new_rank}` `{old_code}`
  `{new_code}`, plus `{rank}` (the new rank's name without its code, e.g.
  `Private First Class`) and `{old}`.
- **Where the insignia comes from**, in order:
  1. `insignia`, keyed by code (`E-3`) or full rank name. This is only needed
     to override a rank's image.
  2. The rank's `badge.img`.
  3. The rank role's Discord icon.
- **Bar colour:** `colour` if set, otherwise the rank role's own colour,
  otherwise gold.
- A template with a mistake falls back to the default.
- Only the pilot is pinged, never a role or `@everyone`.
- `style: text` posts the old plain `message` instead.

Announced: an EARNED rank above the highest the pilot held. Not announced: a
pilot's first rank, ranks re-earned after a campaign reset (which strips every
rank -- announcing those would flood the channel), demotions, and granted
ranks.

### `officer_roles`

```yaml
officer_roles:
  O-1: {add: [Officer, Junior Officer]}
  O-4: {add: [Senior Officer], remove: [Junior Officer]}
  O-7: {add: [General Officer], remove: [Senior Officer]}
```

Keyed by the code in a rank's name, or the full rank name. The roles are
worked out from the pilot's highest rank -- every step at or below it, in
ladder order -- not from the step just crossed. So a pilot who skips a rung
still passes it, a demotion below O-4 gives Junior Officer back, and a
campaign reset takes every officer role away. Granted ranks count: an O-10 is
above O-7 and gets General Officer.

**Names or IDs.** Every role here -- in `officer_roles`, and the rank roles
in CreditSystem's achievements -- may be a name or a Discord ID, mixed freely.
They are all resolved to the role's ID before comparing, so a role added by ID
at O-1 and removed by name at O-4 is still recognised as one role.

**Inactivity decay.** Officer roles follow the RANK role, whenever and however
it changes -- see `rank_decay` below for making that happen promptly.

The roles must exist in Discord, and the bot's role must sit above them.
Problems are logged, and listed by `/ranks sync`.

**After enabling, run `/ranks sync` once.** It applies officer roles to every
member, so pilots who already hold O-4 get Senior Officer now rather than at
their next promotion.

## Inactivity decay: `rank_decay`

InactivityDecay deducts credits but leaves Discord roles alone. CreditSystem
only re-checks a pilot's rank when they **disconnect** -- and an inactive pilot
isn't connecting -- so a pilot decayed from O-6 credits to E-4 credits kept the
Colonel role, and Senior Officer with it, until they next flew.

```yaml
DEFAULT:
  rank_decay:
    campaign_id: 1          # the campaign InactivityDecay deducts from
    interval_minutes: 60
    dry_run: true           # only log; turn off once the log looks right
```

Every `interval_minutes` the master node lowers each member's rank role to what
their credits and hours earn now. Officer roles follow by themselves.

It cannot fight CreditSystem:

- **Same inputs** -- the `credits` table for `campaign_id`, and flight hours by
  CreditSystem's own formula (the campaign's servers, inside its dates).
- **Same rule** -- the highest achievement met, combined ones included.
- **Demotions only.** Promotions stay CreditSystem's, on disconnect.
- **Nothing outside a running campaign**, as CreditSystem does nothing then.
- **Skipped, never guessed at:** members with no linked DCS account, and
  members holding a grant. With several linked accounts the best one counts.

Check the campaign first -- `SELECT id, name, start, stop FROM campaigns;` --
and that it is the one InactivityDecay is configured with. Then watch the log
for `JSH Ranks: decay check`, or run `/ranks decay` to see the list, before
setting `dry_run: false`. `/ranks decay apply:True` applies it once on demand.

One deliberate difference: a session the bot left with `hop_off` before
`hop_on` (see `jsh_statfix`) is skipped rather than counted negative.
CreditSystem errors on such a row and so never demotes that pilot; counting it
would demote on hours never lost.
