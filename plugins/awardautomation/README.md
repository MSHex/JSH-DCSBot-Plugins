# AwardAutomation 1.11

AwardAutomation is a standalone DCSServerBot 3.x plugin. Version 1.6 provides
the reusable award/credit ledger and automates seven Logbook medals from
campaign statistics, qualifications, and optional Hardcore sessions. It does
not modify CreditSystem, Logbook, Pilot Status, Hardcore, or any core bot file.

## Automated awards

| Rule | Award ID | Requirement | Credits | Repeats |
|---|---:|---|---:|---|
| Air Force Cross | 12 | Campaign K/D strictly over 50 and at least 1,000 campaign flight hours | 4,500 | No |
| Airman's Medal | 14 | Every 150 campaign hours in configured cargo aircraft | 2,500 | Yes |
| Aerial Achievement Medal | 17 | First 50 campaign A/A kills | 1,500 | No |
| Air Achievement Medal | 28 | 10 consecutive qualifying Hardcore sessions | 1,000 | No |
| Air Commendation Medal | 24 | Every 100 pilots rescued or enemy pilots captured (jsh_csar) | 1,500 | Yes |
| Combat Action Medal | 18 | Every 500 campaign flight hours | 750 | Yes |
| Combat Readiness Medal | 26 | Hold valid AAR and IFR qualifications together | 500 | After expiry/reset cycle |

## Campaign statistical rules

Statistical rules read the UserStats `statistics` table and restrict every
measurement to the configured `campaign_id`. Each rule can use `scope: campaign`
to combine every server assigned to that campaign, or `scope: server` plus a
server/instance selector to count only one campaign server. Their state and
duplicate ledger are scope-aware, so server totals never mix with campaign totals.

- Flight time is the overlap between each sortie and the campaign period.
- A/A kills are `kills_planes + kills_helicopters`; friendly kills are not
  included by UserStats.
- K/D matches DCSServerBot's convention: total kills divided by categorized
  combat deaths. With zero deaths, K/D equals total kills.
- Air Force Cross uses a strict `K/D > 50`, not `>= 50`.
- Airman's Medal and Combat Action grant every crossed milestone. If a scan
  sees several newly crossed milestones, each missing cycle is granted once.

Cargo time is determined from exact, case-insensitive `statistics.slot` values.
The supplied list is:

```yaml
aircraft_types:
  - C-130J-30
  - Hercules
  - CH-47Fbl1
  - UH-1H
  - Mi-8MT
```

Adjust this list to the exact internal slot names used by the server. This is an
aircraft classification, not proof that a particular sortie carried cargo.

## Combat Readiness rule

- A valid AAR qualification and a valid IFR qualification must exist together.
- The first qualifying combination grants the configured Logbook award and 500
  credits in one database transaction.
- The cycle remains locked if only AAR or only IFR expires.
- The cycle resets only after there are no valid AAR qualifications and no valid
  IFR qualifications at the same scan.
- After reset, the pilot must earn both categories again.
- A unique `(pilot, rule, cycle)` ledger prevents duplicate medals and payouts.

An expired qualification is detected from `expires_at`, even if Logbook has not
deleted the expired row yet. Because the reset requires the plugin to observe
both categories invalid together, keep the default one-minute scan interval and
do not stop the bot while qualifications are being expired and reissued.

## Hardcore streak rules

When the standalone Hardcore v2.0 plugin is loaded, AwardAutomation reads its
settled `hardcore_sessions` records. The Hardcore medal is always restricted to
the configured campaign ID and the server(s) under `hardcore`:

| Streak | Award ID | Award | Credits |
|---:|---:|---|---:|
| 10 sessions | 28 | Air Achievement Medal | 1,000 |

A session counts only when all of the following are true:

- it is settled;
- it started in Hardcore mode;
- Hardcore was not revoked during the session; and
- it contains at least one completed reward block (`gross_half_units > 0`).

The streak is consecutive. A revoked Hardcore session resets it, as does a
billable Normal session. Zero-block disconnects are ignored. These medals are
one-time milestones; the automation ledger prevents repeat payouts.

Set `hardcore.server` to the one instance that runs Hardcore.
Sessions from other servers or campaigns cannot extend or break this streak.

Hardcore is optional. If it is absent or inaccessible, the two streak rules are
skipped while Combat Readiness and all four statistical rules continue normally.
The bot database account needs `SELECT` permission on `hardcore_sessions` for
streak evaluation.

## Installation

1. Stop DCSServerBot.
2. Put `awardautomation.zip` in the bot's `plugins` directory.
3. Add the plugin after its dependencies in `config/main.yaml`:

```yaml
opt_plugins:
  - logbook
  - awardautomation
```

`mission` and `creditsystem` must also be enabled. Start the bot; DCSServerBot
will unpack the archive and create the plugin tables automatically.

For Hardcore medals, also enable `hardcore`. Loading it before AwardAutomation
is recommended:

```yaml
opt_plugins:
  - logbook
  - hardcore
  - awardautomation
```

For customization, copy `plugins/awardautomation/config/awardautomation.yaml` to
`config/plugins/awardautomation.yaml`. Configuration stored under `config/`
is separate from the plugin and survives plugin replacement.

## Required Logbook records

Awards are selected by stable `logbook_awards.id` values. Names are retained as
informational labels and produce a warning if they disagree with Logbook, but
the ID is authoritative. The supplied configuration uses the IDs exported from
this installation:

| Rule | Award ID | Expected Logbook name |
|---|---:|---|
| Air Force Cross | 12 | Air Force Cross |
| Every 150 campaign cargo hours | 14 | Airman's Medal |
| First 50 campaign A/A kills | 17 | Aerial Achievement Medal |
| Combat Readiness | 26 | Combat Readiness Medal |
| Hardcore 10 sessions | 28 | Air Achievement Medal |
| Every 100 rescued/captured pilots | 24 | Air Commendation Medal |
| Every 500 campaign flight hours | 18 | Combat Action Medal |

`Aerial Achievement Medal` is a separate award with ID 17 and is not the
10-session Hardcore medal. When an external v1.3 configuration has only the old
`award:` field, AwardAutomation automatically uses the built-in ID for each
known rule and logs a migration warning. When an older external configuration
does not contain the four statistical rules, v1.6 uses built-in campaign-scoped
defaults. Legacy per-rule `server:` values remain accepted, but only a rule
explicitly set to `scope: server` uses its server as a statistical filter.

Qualifications are also matched by their stable database IDs. This server's
configured qualification IDs are:

```yaml
qualifications:
  aar_ids: [15]
  ifr_ids: [16]
```

The startup log warns if either ID does not exist in `logbook_qualifications`.

## Existing pilots

The safe default is:

```yaml
bootstrap_existing: false
```

Pilots already holding valid AAR and IFR when the plugin first scans them are
registered as locked without a retroactive medal or payout. They become eligible
after both categories expire together and are earned again. Existing pilots who
already meet a Hardcore milestone are likewise baselined without retroactive
payment. That inherited streak must end before a fresh streak can earn the
baselined medal. A pilot below the next milestone can still earn it normally.

The same safety applies to statistical rules. Existing one-time achievements
are locked without payment. For recurring awards, completed milestones become
the baseline and only the next newly crossed milestone is awarded. For example,
a pilot first seen with 370 cargo hours has the next Airman's Medal due at 450
hours.

Set `bootstrap_existing: true` **before the plugin's first scan** if current
holders should receive retroactive medals and credits. Recurring rules grant
every completed milestone when bootstrapping: 370 cargo hours produces the
150-hour and 300-hour cycles. Changing the setting later does not alter progress
already registered in the state table.

## Campaign and server scopes

The reward destination is a stable campaign database ID. This installation uses:

```yaml
campaign_id: 1

hardcore:
  server: your-instance-name
```

Campaign ID 1 currently represents `Jokers' Initial Campaign`. Its name is read
only for Discord messages and citations, so renaming it does not break tracking.
The plugin requires the campaign to exist and be active before granting a medal
or credit reward.

Every statistical medal chooses one tracking scope:

```yaml
rules:
  air_force_cross:
    scope: campaign

  aerial_achievement:
    scope: server
    server: your-instance-name
```

`scope: campaign` combines missions from every `campaigns_servers` row for
campaign ID 1. `scope: server` resolves an exact DCSServerBot server name or an
exact DCS instance name, verifies that the resulting server belongs to campaign
ID 1, and filters `missions.server_name` accordingly. Credits from either scope
still go into the same campaign ID 1 wallet.

Air Achievement does not accept an independent scope. It
always filters `hardcore_sessions` by both `campaign_id: 1` and the resolved
`hardcore.server`. Combat Readiness remains global because Logbook qualification
records do not contain server provenance; its credits still go to campaign ID 1.

At startup the plugin validates the campaign, server membership, scope values,
Hardcore server, award IDs, and qualification IDs. Invalid configuration holds
the affected award instead of issuing a medal or credits against the wrong scope.

Example award configuration:

```yaml
rules:
  combat_readiness:
    award_id: 26
    award_name: Combat Readiness Medal
  air_force_cross:
    award_id: 12
    award_name: Air Force Cross
  airmans_medal:
    award_id: 14
    award_name: Airman's Medal
  aerial_achievement:
    award_id: 17
    award_name: Aerial Achievement Medal
  air_achievement:
    award_id: 28
    award_name: Air Achievement Medal
  air_commendation:
    award_id: 24
    award_name: Air Commendation Medal
  combat_action:
    award_id: 18
    award_name: Combat Action Medal
```

## Air Commendation Medal: rescues and captures (1.12)

The Air Commendation Medal is no longer a Hardcore streak. It is paid for
every `rescues_per_award` (100) pilots a player rescued or enemy pilots they
captured, as `jsh_csar` records them in `jsh_csar_rescues`: every CSAR
script, Joker's ADV_CSAR, and Foothold's "Enemy Pilot Capture" (`RedPilot`).
Only rescues inside the campaign's dates and on its servers count; `scope:
server` with `servers:` narrows it like the other statistical rules.

```yaml
air_commendation:
  enabled: true
  repeat: true
  award_id: 24
  award_name: Air Commendation Medal
  credits: 1500
  rescues_per_award: 100
  scope: campaign
```

Without `jsh_csar` installed the rule logs a warning at startup and awards
nothing. With `bootstrap_existing: false`, rescues already on record at the
first scan are baselined: the first medal comes at the next full 100.

## Unrelated Cloud schema errors

An error logged as `Plugin "Cloud not loaded"` with `Parsed key: type: two
times in schema files` is raised while validating the Cloud plugin's own schema.
AwardAutomation has its own isolated schema directory and does not load or alter
Cloud. Check the installed `plugins/cloud/schemas` directory for duplicate or
stale schema files if that error continues.

## Repeatable or one-time: `repeat` (1.11)

Every rule takes `repeat: true` or `repeat: false`. Leave it out and each rule
behaves as it always has.

| Rule | `repeat: true` | `repeat: false` | Default |
| --- | --- | --- | --- |
| `combat_readiness` | again after both qualifications lapse and are re-earned | once | true |
| `air_force_cross` | every further `minimum_flight_hours` while K/D stays above `kd_ratio_over` | once | false |
| `airmans_medal` | every `hours_per_award` | first `hours_per_award` only | true |
| `aerial_achievement` | every further `air_kills` | once | false |
| `combat_action` | every `hours_per_award` | first `hours_per_award` only | true |
| `air_commendation` | every `rescues_per_award` | first `rescues_per_award` only | true |
| `air_achievement` | again for each new streak after one breaks | once | false |

Switching a rule never pays twice for a milestone already paid, and turning
`repeat` on for a one-time rule does not pay out past milestones for pilots
locked at their first scan.

## Announcing awards in a channel

Set `announce.channel` (or the older `notify_channel`) to a Discord channel
ID — General, say — and every Logbook award and qualification is congratulated
there, **whether AwardAutomation, jsh_cq, jsh_awards or an admin's `/award`
granted it**. The card mentions the pilot, shows the award's ribbon (drawn by
the Logbook, as on `/pilot status`) and picture, the citation, credits paid and
who signed it off. Qualification renewals are announced as renewals.
`announce.awards` / `announce.qualifications` switch either off.

Each grant is posted once (`awardautomation_announced`). On the first start
everything already in the Logbook is recorded silently, and anything older than
`announce.lookback_hours` when first seen is skipped. Pilots who used
jsh_ranks' `/rankup-ping off` get the card without the ping. `notify_pilot`
controls the DM separately.

## Server-boost medals (1.16)

```yaml
boosts:
  enabled: true
  channel: 123456789012345678     # where Discord posts "X just boosted the server!"
  tiers:                          # these are the defaults
    - {boosts: 2, award: Meritorious Service Medal, credits: 2000}
    - {boosts: 4, award: Legion of Merit, credits: 3000}
```

1 boost earns nothing, 2 the first medal, 3 nothing more, 4 the second medal
on top. A member who stops boosting loses both medals and their credits
(never below 0) within five minutes. The medals go to the member's linked
DCS player and are announced like any other award.

**How boosts are counted.** Discord gives a bot no per-member boost count and
says nothing when a boost lapses. It does post a system message for every new
boost (with the number, if several were bought at once), and it says when a
member's current unbroken run of boosting began. A member's boosts are the
boost messages they posted since then; on first start the plugin reads the
channel's whole history, so past boosts count. So:

- **Every boost lapsing is seen**, and an old run never counts toward a new one.
- **Some boosts lapsing, while others remain, is not.** Correct it with
  `/awardautomation boosts @member <count>`, which applies to the current run
  only and resets when they stop boosting. Without a count, it shows what
  the bot counted.
- A medal an admin revokes stays revoked until the member's next run.

**Medals already granted by hand.** A member who already holds the medal when
the bot first counts enough boosts keeps that one medal: no second medal, no
second payment. From then on it follows their boosts and comes off when they
lapse, without deducting credits the bot never paid. A holder the bot counts
too few boosts for is left alone entirely.

Leave the boost medals out of `manual_rewards`.

## Credits for awards granted by hand (1.15)

AwardAutomation's rules pay their own medals. An award granted any other way
(an admin's `/award grant`, jsh_awards…) pays nothing unless it is listed:

```yaml
manual_rewards:
  Legion of Merit: 2000     # award name, any case, or its Logbook ID
```

Within a minute of the grant the pilot is paid once, into `campaign_id`'s
credits (capped by CreditSystem's `max_points`), logged in `credits_log` and
the audit channel. It goes through the automation ledger, so `/award revoke`
takes the credits back and the announcement card shows them. Grants older
than `announce.lookback_hours` (72 h) when first seen are not paid, so turning
this on never pays historical awards.

## Revoking an automatic award (1.10)

Logbook's `/award revoke` deletes the award; on its next scan (within
`scan_interval_minutes`) AwardAutomation sees that the award it granted is
gone and takes back the credits it paid, never below 0, with a
`credits_log` entry (`award_revoked`) and an audit message. The medal is not
awarded again for that milestone. Revoking an award that was granted by hand
changes no credits. Awards revoked before 1.10 are recorded as revoked
without any deduction.

## Server and instance names (1.9)

Every `server` / `servers` entry may be a server name (`servers.yaml`, as
shown in the DCS list) or an instance name (the key under `instances:` in
`nodes.yaml`). Instance names are looked up in the database and, since 1.9,
in the running bot too, so an agent node's instance the `instances` table
lacks still resolves.

## Statistical rules on several servers (1.8)

Any statistical rule (`air_force_cross`, `airmans_medal`, `aerial_achievement`,
`combat_action`) with `scope: server` takes a `servers` list. The figures on
all listed servers are added together:

```yaml
    aerial_achievement:
      air_kills: 50
      scope: server
      servers:
        - JSH Dynamic Campaign NA
        - DCS.dcs_serverrelease
```

Each server must be in the campaign. A single `server:` still works and keeps
its progress; switching a rule to a list starts its progress afresh, because
progress is stored per set of servers.

## Hardcore on several servers (1.7)

```yaml
hardcore:
  servers:
    - JSH Dedicated Campaign
    - DCS.dcs_serverrelease
```

Sessions on every listed server (or instance) count toward the Hardcore
medals, as one streak, newest session first. A single `server:` still works.

## Resilience (1.7)

- A `statistics` row with `hop_off` before `hop_on` (left by the bot's own
  `close_all_statistics`) no longer stops the scan; it counts as zero time.
  Before, one such row anywhere in the campaign made **every** scan fail and
  stopped the reconcile loop until the bot restarted.
- A server-scoped rule whose `server` cannot be used -- unknown, an instance
  name that matches two servers (as after a node move), or a server outside
  the campaign -- now skips only that rule, with the reason in the log.
  Before, it aborted and rolled back every other statistical rule for every
  pilot, on every scan.
- The reconcile loop survives any scan error and retries next interval.

`tests/awardautomation_e2e_check.py` runs the real plugin against
PostgreSQL with DCSServerBot's schema and covers all of the above.

## Discord Commands

| Command                 | Parameter | Channel | Role      | Description                                                                                              |
|-------------------------|-----------|---------|-----------|----------------------------------------------------------------------------------------------------------|
| /awardautomation status | user      | all     | DCS Admin | Qualifications, campaign-stat progress, next recurring thresholds, Hardcore streak and rule states.      |
| /awardautomation scan   | [user]    | all     | DCS Admin | Run reconciliation now for one pilot, or everyone.                                                       |
| /awardautomation boosts | user [count] | all  | DCS Admin | Show a member's counted server boosts, or correct them for their current run of boosting.               |

All replies are ephemeral.

## Tables

| Table                    | Holds                                                                       |
|--------------------------|-----------------------------------------------------------------------------|
| `awardautomation_state`  | Per pilot and rule: locked/eligible state and the last cycle paid.          |
| `awardautomation_ledger` | Every medal and payout granted, once per pilot, rule and cycle.             |

Both reference `players(ucid)` with `ON UPDATE CASCADE ON DELETE CASCADE`.

Automatically granted medals are stored in `logbook_pilot_awards`, so they and
their ribbons appear in `/pilot status` without changing RankStatus.
