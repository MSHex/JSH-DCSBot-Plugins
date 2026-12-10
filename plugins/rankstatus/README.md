# RankStatus

RankStatus is a standalone DCSServerBot plugin that adds `/pilot status` without modifying the built-in CreditSystem.
It reads campaign credits, campaign flight time, rank thresholds, combat statistics, preferred airframes, and squadron
membership, then adds the pilot's Logbook qualifications (with dates), awards and generated ribbon rack to the
status card. Pilots and admins also see when the pilot was last on the servers. When the optional
Punishment and Hardcore plugins are enabled, it can also show private discipline and Hardcore information.

## Requirements

- DCSServerBot 3.x
- Mission, UserStats, GameMaster, CreditSystem, and Logbook plugins
- An active campaign
- CreditSystem `achievements` configured in `config/plugins/creditsystem.yaml`

No database migration or RankStatus configuration file is required.

Punishment and Hardcore remain optional. RankStatus will continue to load and `/pilot status` will continue to work
when either plugin is absent or temporarily unavailable.

## Installation

1. Copy `rankstatus.zip` into the DCSServerBot `plugins` directory.
2. Add `rankstatus` to `opt_plugins` in `config/main.yaml`:

```yaml
opt_plugins:
  - logbook
  - rankstatus
```

3. Restart DCSServerBot. The archive is unpacked automatically and `/pilot status` is registered with Discord.

When updating an existing RankStatus installation, fully stop the bot, remove the old `plugins/rankstatus` directory,
rename the downloaded archive to `rankstatus.zip`, place it in `plugins`, and start the bot again. This prevents a web
browser's duplicate filename or an old extracted copy from leaving the previous command active.

Players need the configured DCS Discord role. The selected user must have a linked DCS account.

## Configuration

RankStatus has no configuration file of its own. It reads the ranks from
`creditsystem.yaml` (and granted ranks from `jsh_ranks.yaml` when that plugin
is installed), so there is nothing to add under `config/plugins/`.

## Discord Commands

| Command       | Parameter | Channel | Role | Description                                                                                  |
|---------------|-----------|---------|------|----------------------------------------------------------------------------------------------|
| /pilot status | [user]    | all     | DCS  | A linked pilot's campaign status, combat record, profile, qualifications, awards and ribbon rack. Defaults to you. |

Ephemeral or public according to the bot's usual `ephemeral` setting.

## Data and privacy

- Rank, credits, flight time, K/D, friendly kills, and preferred airframes use the selected active campaign.
- Preferred airframes are the three aircraft with the most completed campaign flight time.
- Squadron membership, current penalty points, and Hardcore mode represent the pilot's current state.
- Qualifications and awards are from the Logbook. Qualifications show when they were granted and, if they lapse,
  until when (`AAR (23 Oct 26 – 21 Apr 27)`); expired ones are struck through and listed last.
- **Last on our servers** is the latest `last_seen` across every DCS account linked to the Discord user, shown as a
  timestamp in the viewer's own time zone plus how long ago in days, weeks, months or years (`3 weeks ago`). If
  they're on a server right now it says so instead.
- Pilots can see their own last-seen time, Punishment and Hardcore information. Only members with the DCS Admin role
  can see those private fields for another pilot. When the reply is public (the bot posts publicly in a server's
  admin channel), last seen and discipline are left off the card and sent in a second message only the viewer sees.
- Campaign credits lost to friendly kills are calculated from actual CreditSystem deductions whose stored punishment
  remark matches the configured `kill` or `collision_kill` reason. Older entries may not match if those reason strings
  were changed after the deduction was recorded.
