# jsh_tasking

A weekly tasking board in a dedicated, read-only Discord channel, modelled on
the "BLACK HORSE 02" event post. One post per event (Friday, Sunday, ...),
each with its own admin-written briefing, aircraft, taskings and sign-ups:
sign-ups by fixed-wing or rotary-wing aircraft or support role, the taskings
flown in each aircraft, flight packages under a callsign, intel links, persistent extra
messages, and scheduled pings. Runs on the **master** node only.

## What happens each week (UTC)

| When | What |
| --- | --- |
| `reset` (MON 00:00) | Channel is cleared (pinned messages kept), made read-only, the persistent boards are reposted, then one post per event. **Each event's briefing, missions, aircraft and taskings carry over**; sign-ups start empty. |
| `ping` (MON 19:00) | Every role in `pilot_roles`, with a link to every event's post. |
| `reminder` (THU 19:00) | Pings `pilot_roles` (e.g. @Pilots) again, with a link to every event's post. Individual pilots are not pinged. |

A reset missed while the bot was down runs as soon as it is back. A ping or
reminder more than `grace_hours` late is skipped.

> **First start posts immediately and clears the channel.** Point `channel`
> at an empty channel made for this.

## Missions and their briefings

A mission carries the briefing shown at the top of a post. Admins add, edit and
delete missions from Discord; `/tasking choose what: missions` picks which
ones a post shows (Friday and Sunday can share one or have their own). Editing
a mission redraws every post that shows it.

The form has a **subtitle** and **four section boxes**. In each box the first
line is the heading and the rest is its text:

```
SITUATION
For twenty years the inner German border has been the most watched line on earth.
```

shows as **SITUATION** in bold with the text under it. An empty box removes
that section. With two missions on one post, each starts with its name
underlined.

**Formatting.** The text is Discord markdown: `**bold**`, `*italic*`,
`__underline__`, `~~strike~~`, `- ` and `1. ` lists, `> ` quotes, `` `code` ``,
`||spoilers||`, `[links](https://…)` and custom emoji `<:name:id>`. Mentions
show but do not ping. `#` headings depend on the Discord client inside embeds;
use a heading line (bold) instead.

**Length limits (Discord's).**

| What | Limit |
| --- | --- |
| Subtitle | 256 characters |
| One section box | 4,000 characters |
| **The whole briefing in a post** (every mission on it, headings included) | **4,096 characters** |
| The whole post, sign-ups included | 6,000 characters |

Saving a mission replies with its length, e.g. *Briefing: 1,234 / 4,096
characters*, and says how much is cut if it is over. Past 4,096 the end is cut
off. As sign-ups fill the post toward 6,000, the briefing is shortened from
the end too; sign-ups are never dropped. `/tasking-mission show` previews it.

The pre-1.6 briefing (subtitle, Situation, Objectives, Notes on the post) is
moved onto the post's first mission on the first start, or onto a new
mission named after the post if none was chosen. `/tasking edit` is replaced
by `/tasking-mission edit`.

## Events

```yaml
events:
  - key: friday                       # permanent: sign-ups and buttons are stored under it
    title: Friday Op
    discord_event: 1234567890123456789
  - key: sunday
    title: Sunday Op
    discord_event: 2345678901234567890
```

Each event gets its own post, briefing, aircraft, taskings, sign-ups and
wingleads. Commands that change a post take `event:` (autocompleted; the first
event when left out). Without `events` there is one post, as before 1.2.

**Time from a Discord event.** Set `discord_event` to a scheduled event's ID
(right-click the event > Copy Event ID; needs Developer Mode). The post shows
its start with a link to it, and for a recurring event Discord moves that start
to the next occurrence by itself; the post is redrawn when it does. Without
`discord_event`, or if the event is deleted, the time from `/tasking details`
is shown instead (one warning in the log).

## The tasking post

- **Sign up / change aircraft** — opens a private menu: **Fixed wing** and
  **Rotary wing** are separate drop-downs (up to 4 aircraft in all). Nothing is
  saved until **Submit**. Next comes one tasking menu per aircraft, so a Hornet
  can fly DEAD/Strike while your Ka-50 flies CAS, and **Submit** again. The post
  shows each aircraft's taskings in its own column: `Curse [DEAD★/Strike]`.
- **Capabilities** — with `capabilities:` in the yaml, each aircraft's tasking
  menu offers only what that airframe can fly (no CAP for a Mi-24P). An
  aircraft left out of the table can fly anything; an aircraft that can fly
  none of the event's taskings is signed up without one.

  ```yaml
  capabilities:
    Mi-24P: [DEAD, CAS, Escort, Recon, Logistics, CSAR]
    F-15C:  [CAP, Escort]
  ```
- **Create flight**, **Join flight**, **Leave flight** — flight packages;
  see below.
- **GCI**, **Blue Tactical Commander**, **Game Master** (was Package Planner) — toggle buttons,
  combinable with aircraft. They start their own row in the post.
- **Unsure** (was Tentative), **Declined**, **Withdraw**.
- Link buttons for the intel channel and `intel_links` (5 at most).

Markers (`*` unsure, `+` multiple roles, `★` flight lead) come from `markers:`
and can be changed live with `/tasking marker` — emoji work. A `tentative:`
marker from an older config still works as `unsure`.

## Flight packages

Pilots group into **flights of 1–4** under one callsign, to fly together. They
show at the top of the post as **Packages**, one column per flight:

```
Weasel 1 · SEAD/DEAD · mixed        Viper 2 · CAP · F-16C only
1-1 ★ Red — F-16C                   2-1 ★ Clausewitz
1-2 Grinds — F-16C                  3 open
1-3 Curse — F/A-18C
1 open
```

- **Create flight** (anyone signed up with an aircraft): your aircraft for
  it, its taskings (one or several, a multirole package), its **primary
  role**, and **Similar** (every seat flies your type) or **Dissimilar**
  (mixed). Submit. You're 1-1, the flight lead (★).
- **The callsign** comes from the primary role's pool. With
  `flights.callsigns: random` (default) the bot draws a name no other flight
  in the event uses yet; once all are used, one with the next number
  (`Weasel 2`). With `pick`, the creator chooses from the pool. A helicopter
  flight flying CAS, DEAD, Escort or Recon uses the **Attack helicopters**
  pool. The built-in pools hold traditional USAF/USN/USMC/Army callsigns,
  without DCS's AI AWACS and tanker names or brevity words; list a role
  under `flights.pools` to replace its names.
- **Join flight**: flights with a seat your aircraft can take. In a Similar
  flight, only the lead's type; in any flight, an aircraft that can fly at
  least one of its taskings (`capabilities`). A seat that can't fly them all
  shows its part (`JF-17 [CAP]`). Seats fill **one type per element** (1-1/1-2,
  1-3/1-4), so a mixed four-ship pairs like jets.
- **Multicrew aircraft share a seat.** A flight's four seats are four
  *aircraft*. `AH-64D Pilot` and `AH-64D CPG` are the two crew positions of
  one AH-64D: a CPG joining goes into the first AH-64D in the flight that
  has no CPG yet, so Curse (Pilot) and Fred (CPG) share 1-1:
  `1-1 ★ Curse (Pilot) · Fred (CPG) — AH-64D`. Two crewed AH-64Ds are four
  people in two seats, with two left open. A crew position nobody has taken
  shows as open (`Goku (Pilot) · *CPG open*`). Names ending in Pilot, CPG,
  RIO, WSO, Gunner, Operator, Navigator or Copilot are recognised; list any
  other pair under `multicrew:`. The flight lead is the pilot of the first
  aircraft. **A pilot takes their aircraft with them**: when a pilot leaves
  a flight (Leave flight, Withdraw, Declined or dropping the module), their
  CPG / RIO / WSO leave it too and stay signed up; the next aircraft moves up
  to lead. A back-seater leaving takes nobody.
- **Flight settings** (button), for a flight you're in:
  - **Set radio** (the flight lead, or an admin): the flight's intraflight
    radio, shown at the top of its column (`Radio: 251.500 MHz · CH 12`). A
    frequency, 30–400 MHz with up to three decimals, a channel, 1–126, or
    both, at most 20 characters. It's tidied as written: `251,5` →
    `251.500 MHz`; `ch 7` or `7` → `CH 7`; `251 CH 12` → `251.000 MHz · CH 12`.
    A bare whole number up to 126 is a channel, above that a frequency; a
    decimal point or "MHz" always means a frequency. Empty clears it.
  - **Close to crew / Open to crew** (the pilot of a multicrew aircraft):
    fly without a human back-seater. A closed aircraft shows `*crew closed*`
    instead of `*CPG open*`, and a CPG joining takes another seat. It can't
    be closed while someone is already in it.
- **Several flights per pilot**: a pilot flying two modules can hold a seat
  in a flight for each.
- **Leave flight**: frees your seat. If the lead leaves, the next seat leads;
  an empty flight disappears. Withdraw, Declined and dropping the aircraft
  from your sign-up also free your seats.
- Flights belong to the week and the event, and go at the Monday reset.
- With more flights than the post has room for (25 fields), the rest are
  listed one line each under **More flights**.

Flights replace the per-tasking winglead of 1.7 and earlier; old wingleads
are not carried over.

## Discord Commands

| Command | Who | What |
| --- | --- | --- |
| `/tasking details event:` | admins | Time (`2026-12-15 19:00` UTC, used when the event has no `discord_event`), map, banner, title |
| `/tasking choose what: event:` | admins | Missions (from `/tasking-mission`), fixed_wing, rotary_wing or taskings (from the yaml) for that event, then **Submit** |
| `/tasking-mission add name:` | admins | Add a mission; opens its briefing form |
| `/tasking-mission edit mission:` | admins | Edit its briefing: subtitle + up to 4 sections (prefilled form) |
| `/tasking-mission remove mission:` | admins | Delete it and take it off every post |
| `/tasking-mission show mission:` | anyone | Preview its briefing privately, with its length |
| `/tasking-mission list` | anyone | Missions and the posts using them |
| `/tasking marker kind: value:` | admins | Change the unsure / multiple / winglead marker (every post) |
| `/tasking post event: here: mention: roles:` | admins | Spawn the posts now without a reset (nothing cleared, sign-ups kept); every event unless `event` is given. `here: True` posts in the current channel. `mention` (default **False**) pings `roles` — one or more, typed as `@Pilots @Hexe` or IDs — or `pilot_roles` if left empty. Each event's previous post is removed so only one is live |
| `/tasking reset` | admins | Run the weekly reset now (clears the channel and sign-ups) |
| `/tasking ping which: roles:` | admins | Send the ping or reminder now; `roles` overrides `pilot_roles` |
| `/tasking-board add` | admins | Add a persistent message (form) |
| `/tasking-board edit board_id:` | admins | Rewrite one in place |
| `/tasking-board remove board_id:` | admins | Delete one |
| `/tasking-board list` | anyone | List them with their IDs |

Admins are the Discord user IDs in `admins:` plus members of `admin_roles:`.
Everything an admin changes is kept until an admin changes it again.

## Install

1. Copy `plugins/jsh_tasking` into the bot's `plugins/` and add `jsh_tasking`
   to `opt_plugins` in `main.yaml`.
2. Copy `config/jsh_tasking.yaml` to `config/plugins/` on the master node and
   fill in `channel`, `pilot_roles`, `intel_channel`, `admins`.
3. The bot needs, in that channel: View, Send Messages, Embed Links, Manage
   Messages, Read Message History, and Manage Permissions for `read_only`.
4. Restart. Then `/tasking-mission add`, `/tasking details`, `/tasking choose`.
   To try it without touching the real channel or pinging anyone, run
   `/tasking post here: True` in a test channel (`mention` defaults to False).

## Upgrading from 1.1

The migration keeps everything. On the first start the existing tasking,
with its sign-ups, wingleads and live message, becomes the **first** event in
`events`, and its message is redrawn with the new buttons. Move the
`modules:` list to `fixed_wing:` and `rotary_wing:` (until you do, `modules`
is read as fixed wing), add `events:`, then `/tasking post` or `/tasking
reset` to put up the second post. Existing sign-ups keep their taskings on
every aircraft they picked.

## Limits

Discord allows 5 component rows per message and 25 embed fields, so each
aircraft list and the taskings are capped at 25, a pilot signs up with at most
4 aircraft at a time (one tasking menu each), aircraft nobody has picked are
left out of the post, and an over-long briefing is shortened before any
sign-up is.
