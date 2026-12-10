# jsh_tasking

A weekly tasking board in a dedicated, read-only Discord channel, modelled on
the "BLACK HORSE 02" event post. One post per event (Friday, Sunday, ...),
each with its own admin-written briefing, aircraft, taskings and sign-ups:
sign-ups by fixed-wing or rotary-wing aircraft or support role, the taskings
flown in each aircraft, a winglead per tasking, intel links, persistent extra
messages, and scheduled pings. Runs on the **master** node only.

## What happens each week (UTC)

| When | What |
| --- | --- |
| `reset` (MON 00:00) | Channel is cleared (pinned messages kept), made read-only, the persistent boards are reposted, then one post per event. **Each event's briefing, missions, aircraft and taskings carry over**; sign-ups start empty. |
| `ping` (MON 19:00) | Every role in `pilot_roles`, with a link to every event's post. |
| `reminder` (THU 19:00) | Mentions everyone signed up or unsure, in any event, once each. |

A reset missed while the bot was down runs as soon as it is back. A ping or
reminder more than `grace_hours` late is skipped.

> **First start posts immediately and clears the channel.** Point `channel`
> at an empty channel made for this.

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
- **Winglead** — your taskings across all your aircraft; tick the ones you
  lead, then **Submit**. One winglead per tasking per event. Dropping a tasking
  from your aircraft gives up its winglead.
- **GCI**, **Blue Tactical Commander**, **Game Master** (was Package Planner) — toggle buttons,
  combinable with aircraft. They start their own row in the post.
- **Unsure** (was Tentative), **Declined**, **Withdraw**.
- Link buttons for the intel channel and `intel_links` (5 at most).

Markers (`*` unsure, `+` multiple roles, `★` winglead) come from `markers:`
and can be changed live with `/tasking marker` — emoji work. A `tentative:`
marker from an older config still works as `unsure`.

## Discord Commands

| Command | Who | What |
| --- | --- | --- |
| `/tasking edit event:` | admins | Title, subtitle, Situation, Objectives, Notes (a form, prefilled) |
| `/tasking details event:` | admins | Time (`2026-12-15 19:00` UTC, used when the event has no `discord_event`), map, banner, title |
| `/tasking choose what: event:` | admins | Missions, fixed_wing, rotary_wing or taskings for that event (from the yaml lists), then **Submit** |
| `/tasking marker kind: value:` | admins | Change the unsure / multiple / winglead marker (every post) |
| `/tasking post event: here: mention: roles:` | admins | Spawn the posts now without a reset (nothing cleared, sign-ups kept); every event unless `event` is given. `here: True` posts in the current channel. `mention` (default **False**) pings `roles` — one or more, typed as `@Pilots @Hexe` or IDs — or `pilot_roles` if left empty. Each event's previous post is removed so only one is live |
| `/tasking reset` | admins | Run the weekly reset now (clears the channel and sign-ups) |
| `/tasking ping which: roles:` | admins | Send the ping or reminder now; `roles` overrides `pilot_roles` for the ping |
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
4. Restart. Then `/tasking edit`, `/tasking details`, `/tasking choose`.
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
