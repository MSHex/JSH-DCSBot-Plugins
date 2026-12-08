# InactivityDecay 1.4

Version 1.2 includes the pilot's Discord display name, username, and Discord ID
in staff-channel notices and direct messages. Names are resolved at delivery,
including notices already queued. Sent messages are not edited retroactively.
Names are escaped and notifications do not ping members or roles.

Version 1.3 minimizes pilot DMs and suppresses routine reset messages in both
DMs and the staff channel, including queued messages from previous versions.
To upgrade from 1.1 or 1.2, stop the bot, replace the `plugins/inactivitydecay` folder,
and restart. Keep your external YAML and role IDs. The bot automatically adds
the delivery-status and saved-name columns; no manual SQL or new settings are needed.

## Notification policy

| Event | Pilot DM | Staff channel |
|---|---|---|
| Connection/reset, enrollment, category change | No | No |
| Approved leave starts, ends, or expires | No | Yes |
| Warning before first deduction | Once per cycle | Yes |
| Monthly deduction | No | Yes |
| Warning before E-1/unranked or ranked final removal | Once per cycle | Yes |
| Removal completed, Pilot lost, or Discord departure | No | Yes, when tracking existed |

Routine resets remain in the database ledger. Staff-only audit events can be
delivered after Pilot loss; deductions and role enforcement remain stopped.
Names are saved for audit delivery after departure when available. If neither
a live member nor saved identity is available, the Discord ID is retained.
Approved-leave events and other queued staff notices deliver on the next scan.

Warnings are checked again before delivery against current membership, Pilot
role, exemptions, leave, latest server activity, episode and deadline. Connecting
cancels stale queued warnings even when they were selected before the connection.
`notify_pilot: false` still disables all pilot DMs; staff notices remain enabled.

Pilot warning claims are committed before sending: repeated scans, concurrent
workers and restarts do not retry that warning. Blocked or failed DMs are recorded
for staff, without an automatic retry. This favors avoiding duplicate contact:
a crash between claiming and sending may prevent a warning from reaching the
pilot. The ledger records `attempted`, `sent`, `blocked`, `failed` or `suppressed`.
Staff sends retry on errors; an ambiguous network failure can duplicate a staff
notice, identified by the same notice ID. Already-sent messages are not deleted.

Standalone plugin for DCSServerBot 3.x. Deducts campaign credits for inactive
Discord pilots and eventually removes Pilot and rank roles. It adds its own
commands and database tables; it does not edit core, CreditSystem, Pilot Status,
AwardAutomation, or Hardcore files. Hardcore is not required.

## Policy shipped in this package

| Rule | Behavior |
|---|---|
| Eligibility | Must currently hold the configured Pilot role (`pilot_role_id`) in the Discord guild |
| E-1 / unranked | Remove configured rank roles and Pilot after one calendar month; no credit reads or changes |
| Activity | Connection to any DCS server managed by this bot; flying is unnecessary |
| Credit scope | Campaign ID **1**, once per pilot, regardless of server count |
| Enlisted grace | One calendar month since last activity |
| Officer grace | Two calendar months since last activity |
| Monthly deduction | 10% of the current balance; the deduction rounds down to whole credits |
| Final removal | Strictly more than six calendar months after the first actual monthly assessment |
| Ranked final action | Set campaign credits to 0; remove all configured rank roles, then Pilot |
| Pilot removed / member leaves Discord | Stop tracking and pilot warnings; retain staff audit delivery |
| Reconnect before final action | Reset the inactivity cycle and grace period; previous deductions remain |
| First enrollment | At least seven days before the first assessment; no historical back-charges |
| Schedule | On enabled startup, then every 24 hours; an admin can scan manually |

For example, 10,000 credits become 9,000, then 8,100, then 7,290. A deduction
on 109 credits is 10 credits. Balances below 10 incur a zero-credit assessment;
zero or negative balances are not reduced monthly. These assessments still
start/advance the inactivity clock so an empty wallet cannot prevent removal.
At final removal the balance becomes exactly 0, including a negative balance.

Calendar months preserve the original day where possible (January 31 + one
month is February 28; + two months is March 31). Times are UTC. Actions happen
at the next scan after their deadline. With a first assessment on February 10,
the final removal becomes due after August 10, provided the pilot stays absent.
There are six monthly assessments at most before final removal; there is no
extra seventh deduction at the six-month anniversary.

The enlisted/officer group remains fixed for each absence. Changing between
those groups does not shorten an officer's grace. Moving into or out of E-1 /
unranked status switches policy with at least seven days' notice. Reconnecting
starts a new cycle using the current role group. Monthly deductions do not
directly change ranks; existing rank automation may react to reduced credits.

E-1 and unranked pilots never enter the deduction/six-month removal process.
Their roles are removed after one month (subject to first-enrollment notice),
even if they have no wallet or campaign 1 is inactive. An unexpected positive
credit balance is left untouched. They still need a verified DCS link and
last-seen record to measure server inactivity reliably.

“Unranked” means Pilot is present but none of the configured E-2–E-9S or O-1–O-7
roles are present. E-1 follows the same policy. If E-1 coexists with a higher
recognized rank, the higher rank determines policy. All configured rank roles,
including E-1, are included in a completed removal. Configure every rank ID
correctly so a missing ID does not misclassify a higher-ranked pilot as unranked.

## Install

1. Copy the `inactivitydecay` folder into the bot's `plugins/` folder, so that
   `plugins/inactivitydecay/commands.py` exists.
2. Add `inactivitydecay` to `opt_plugins` in `config/main.yaml`. It needs
   `creditsystem` loaded too; `mission` is a core plugin.
3. Copy `config/inactivitydecay.yaml` to `config/plugins/inactivitydecay.yaml`
   and edit that copy.
4. Set `pilot_role_id`, `e1_role_ids`, every enlisted rank role from E-2
   through E-9S, and every officer rank role. Include your E-9 variants.
   Use Discord Developer Mode > Copy Role ID. Names are not used for matching.
5. Set `notify_channel` to your staff channel, or make sure the bot's audit
   channel is configured. Optionally add exempt role IDs.
6. Keep `enabled: false` at first. Start the bot; it creates its tables and
   registers `/inactivity`. Run `/inactivity preview` and review eligibility,
   balances, skipped records and dates in the CSV.
7. Set `enabled: true` and restart. The first applied scan enrols pilots and
   starts their notice periods. A preview never starts a timer or writes state.

Example list syntax (replace these illustrative IDs with your real IDs):

```yaml
DEFAULT:
  enabled: false
  campaign_id: 1
  pilot_role_id: 111111111111111111
  e1_role_ids:
    - 555555555555555555 # Replace with your E-1 role ID
  enlisted_role_ids:
    - 222222222222222222 # E-2; add every other enlisted role below
  officer_role_ids:
    - 333333333333333333 # O-1; add every other officer role below
  exempt_role_ids: []
  deduction_percent: 10
  removal_months: 6
  rollout_notice_days: 7
  warning_days: 7
  notify_pilot: true
  notify_channel: 444444444444444444
```

All three rank lists must be populated and must not overlap. Pilot must be a separate
role. Role IDs must belong to this Discord guild and cannot be managed integration
roles or @everyone. The plugin is designed for the bot's primary Discord guild.

The bot needs Server Members Intent, permission to fetch members, Manage Roles,
and access to send messages in the staff channel. Its role must be above the
configured roles and the members being processed. The Discord owner cannot be
processed for final removal. A failed permission check prevents final zeroing;
it appears in the log and scan report for staff to resolve.

The package uses the bot's existing Python dependencies. No extra dependency
installation or manual SQL is required. Keep a copy of the external YAML and a
database backup. Normal updates do not require editing or patching core
files, but a clean reinstall/deletion of custom plugins still requires restoring
this plugin, and future bot API changes can require compatibility updates.

## Configuration

Every key, its range and its meaning are in `schemas/inactivitydecay_schema.yaml`,
which the bot validates on load. Only `DEFAULT` is read: decay is guild-wide,
not per server.

## Upgrade to 1.4

Nothing to do. On the first start the bot runs `db/update_v1.3.sql`, which adds
foreign keys to `players` and `campaigns`: a UCID change now carries into the
plugin's tables, and deleting a player or campaign removes their rows. Existing
rows are not re-checked, so an old orphan cannot block the upgrade. The ledger
keeps no player FK: staff events (leave, resume, reinstate) are recorded with
an empty UCID.

`tests/inactivitydecay_e2e_check.py` runs the real plugin against PostgreSQL
(fresh install and the 1.3 upgrade) with a simulated Discord guild, over seven
months: enrolment, warning DMs, monthly 10% deductions, E-1 removal,
exempt roles, two-UCID skips, a returning pilot, final zeroing and role
removal (ranks first, Pilot last) and staff notices.

## Upgrade from 1.0

Stop the bot, replace the `plugins/inactivitydecay` folder, and update your
existing `config/plugins/inactivitydecay.yaml` (it takes precedence over the
bundled template):

```yaml
  pilot_role_id: 111111111111111111
  e1_role_ids: [] # Replace [] with [YOUR_ACTUAL_E1_ROLE_ID]
```

Keep both keys inside `DEFAULT`. Keep your existing E-2–E-9S and O-1–O-7 IDs.
Do not put E-1 in `enlisted_role_ids`. An empty E-1 list blocks scans until it
is configured. Use `enabled: false` while checking `/inactivity preview`.
No manual database migration is needed. Existing ranked assessment dates and
ledger records remain. Old completed-removal locks are retired on reconciliation;
pending removal is cancelled for anyone who no longer has Pilot.

## Discord Commands

| Command                | Parameter          | Channel | Role      | Description                                                                 |
|------------------------|--------------------|---------|-----------|-----------------------------------------------------------------------------|
| /inactivity preview    | [user]             | all     | DCS Admin | Read-only CSV of planned actions; optionally for one member.                |
| /inactivity scan       | [user]             | all     | DCS Admin | Apply due actions now. Needs `enabled: true`.                               |
| /inactivity leave      | user, days, reason | all     | DCS Admin | Exempt a pilot for `days`; 0 means indefinite.                              |
| /inactivity resume     | user               | all     | DCS Admin | End approved leave. Exempt Discord roles still apply.                       |
| /inactivity reinstate  | user, reason       | all     | DCS Admin | Reset tracking. Assigns no roles and refunds no credits.                    |

DCS Admin is the bot's role mapping in `config/services/bot.yaml`; holding
Pilot, or Discord's own Administrator permission, does not grant access.
Discord may show the commands to members the check then refuses. All replies
are ephemeral.

Approved leave and exempt roles stop assessments and final removal before the
final zeroing transaction commits. Once protection ends, the next scan grants
a fresh full grace period. Leave records persist across restarts. Exempt roles
must be observed by a scan to establish that protection; the plugin cannot
reconstruct role changes that occurred entirely while it was offline.

Members with both an enlisted and officer role are skipped/protected for staff
review. Several roles in the same group never cause multiple charges. Losing
all higher ranks while retaining Pilot moves the member to the E-1/unranked
rule; losing Pilot ends tracking entirely. Unrelated Discord roles, medals,
qualifications, and flight records are preserved.

Pilot-role loss and Discord departure are handled by Discord events, with REST
eligibility checks during scans and before every role removal. Active tracking,
leave records, pending removal, and queued warnings are cleared. Staff audit
events remain queued for delivery. Existing credits
are not changed merely because an admin removes Pilot or the member leaves.
Already committed deductions are not refunded. Historical ledger records remain.
The plugin removes ranks first and Pilot last, then stops; it does not keep
stripping roles later, enforce a permanent removal lock, or automatically restore
roles. Staff can reassign Pilot normally without `/inactivity reinstate`; a new
cycle with enrollment notice begins on the next scan.

The bot needs to be online to observe role-loss events. A scan catches members
still missing Pilot or absent from Discord after an outage. It cannot reconstruct
Pilot being removed and restored entirely while offline. A Discord request or
DB transaction already committed before role loss cannot be undone atomically;
subsequent work stops when the loss is observed. If Pilot disappears during an
uncommitted credit assessment, the transaction is rolled back.

## Database and operational behavior

- Reads the same global `players.last_seen` activity source as `/player inactive`,
  across all managed servers. It queries every eligible member directly rather
  than invoking the report command or inheriting its display limit. Immediate
  connection events and currently connected players also prevent inactivity.
- Uses the member's verified 32-character UCID links with a last-seen date.
  With several, the most recently seen UCID is the one whose credits are
  deducted, and flying on any of them counts as activity. Unverified links
  are ignored.
  Ambiguous/unverified links are skipped for all groups; it does not guess
  identities or measure DCS inactivity from Discord activity. Ranked credit
  policies also require an existing wallet and active campaign 1. E-1/unranked
  removal needs neither. It does not create wallets.
- A changed UCID for an existing record requires staff review and `reinstate`.
  Discord departure ends the current cycle rather than preserving it for return.
- Stores tracking, leave, and an audit/outbox ledger in `inactivitydecay_state`,
  `inactivitydecay_leave`, and `inactivitydecay_ledger`. Credit changes also write
  `credits_log` with event `inactivity`. Online CreditSystem balances are refreshed.
- Uses per-member/campaign advisory locks, wallet row locks, transactions, and
  unique ledger entries so repeat scans do not repeat a committed assessment.
- After the first assessment, missed monthly periods during bot downtime catch
  up using the current balance for each period. If final removal is already due,
  it supersedes catch-up. Preview shows the next action, not a complete catch-up
  simulation. Apply CSV describes the decision before execution; the ledger and
  notices record actual committed changes and catch-up assessments.
- Zeroing and Discord role removal cannot share a transaction. After zeroing
  commits, removal is saved as pending. Discord failures are retried on later
  scans without zeroing a second time, only while Pilot remains present. A DCS
  reconnect after that commit does not undo it; loss of Pilot or Discord membership
  cancels the remaining work. E-1/unranked pending removals never touch credits.
- Sends first-assessment, E-1/unranked removal, and ranked final-removal warnings
  when a scan reaches the configured warning window. Monthly deductions and
  administrative changes go to staff only. Resets remain silent.
  A bot outage can cause a warning window to be missed; deadlines are not extended
  automatically for outages or blocked DMs.
- Only warnings can go to pilots. Failed/blocked DM attempts are not retried;
  staff delivery remains available. Up to 200 eligible queued notices are
  processed per scan. Silent reset backlogs are excluded before that limit.
  Large warning/audit rollouts can take several scans; review the staff log.
- Disable via `enabled: false` and restart to stop automated wallet/role changes.
  Tracking remains; re-enabling resumes due work, including catch-up. Disable
  is not a leave exemption and does not pause individual deadlines.

## Validation included

Developed against the supplied DCSServerBot source version **3.0.4.27**.
The package includes 61 tests: calendar boundaries, grace periods, compounding,
rollout, reconnect resets, exemptions, duplicate scans, verified-link checks,
transaction rollback, removal permission failure, Discord retry behavior, E-1 /
unranked removal without a wallet, strict Pilot eligibility, Discord departure,
mid-scan cancellation, and fresh enrollment after Pilot is re-granted. Notification
tests cover old reset backlogs, destination routing, reconnect cancellation,
blocked DMs, staff retries, concurrent claims, and restart/crash behavior.
Service tests use a transactional database double and mocked Discord operations;
they do not prove a live PostgreSQL deployment or Discord permission setup.
The disabled/configured YAML templates validate, and invalid percentage, role
type, and rollout settings are rejected. Python syntax compilation passes.

From the bot root using its Python environment:

```text
python -m unittest plugins.inactivitydecay.tests.test_rules plugins.inactivitydecay.tests.test_service plugins.inactivitydecay.tests.test_notifications -v
```

No changes have been applied to your live server. Start with the disabled preview
and review a known enlisted and officer member before enabling the policy.
