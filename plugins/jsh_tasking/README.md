# jsh_tasking

A weekly tasking board in a dedicated, read-only Discord channel, modelled on
the "BLACK HORSE 02" event post: an admin-written briefing, sign-ups by module
or support role, a DCS tasking and winglead per pilot, intel links, persistent
extra messages, and scheduled pings. Runs on the **master** node only.

## What happens each week (UTC)

| When | What |
| --- | --- |
| `reset` (MON 00:00) | Channel is cleared (pinned messages kept), made read-only, the persistent boards are reposted, then the tasking. **The briefing, missions, modules and taskings carry over**; sign-ups start empty. |
| `ping` (MON 19:00) | Every role in `pilot_roles`, with a link to the tasking. |
| `reminder` (THU 19:00) | Mentions everyone signed up or tentative. |

A reset missed while the bot was down runs as soon as it is back. A ping or
reminder more than `grace_hours` late is skipped.

> **First start posts immediately and clears the channel.** Point `channel`
> at an empty channel made for this.

## The tasking message

- **Aircraft** — one or more of the chosen modules. Choosing again replaces them.
- **Taskings** — one or more of SEAD / DEAD / CAP / Strike / LOGI / …, shown
  after your name: `Curse [SEAD★/DEAD]`.
- **GCI**, **Blue Tactical Commander**, **Package Planner** — toggle buttons,
  combinable with aircraft.
- **Winglead** — opens a picker of your taskings; one winglead per tasking per
  week. Untick to step down.
- **Tentative**, **Declined**, **Withdraw**.
- Link buttons for the intel channel and `intel_links` (5 at most).

Markers (`*` tentative, `+` multiple roles, `★` winglead) come from
`markers:` and can be changed live with `/tasking marker` — emoji work.

## Discord Commands

| Command | Who | What |
| --- | --- | --- |
| `/tasking edit` | admins | Title, subtitle, Situation, Objectives, Notes (a form, prefilled) |
| `/tasking details` | admins | Time (`2026-12-15 19:00` UTC), map, mods, host, banner, title |
| `/tasking choose what:` | admins | Missions, modules or taskings for this tasking (from the yaml lists) |
| `/tasking marker kind: value:` | admins | Change the tentative / multiple / winglead marker |
| `/tasking post here: mention: roles:` | admins | Spawn the menu now without a reset (nothing cleared, sign-ups kept). `here: True` posts in the current channel. `mention` (default **False**) pings `roles` — one or more, typed as `@Pilots @Hexe` or IDs — or `pilot_roles` if left empty. The previous menu is removed so only one is live |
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

## Limits

Discord allows 5 component rows per message and 25 embed fields, so modules
and taskings are capped at 25 each, modules nobody has
picked are left out of the embed, and an over-long briefing is shortened
before any sign-up is.
