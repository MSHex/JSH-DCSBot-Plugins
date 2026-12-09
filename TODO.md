# TODO and handoff

What is open, who has it, and what someone picking it up needs to know.
Update this file in the same PR that closes or adds an item.
Last updated 2026-12-04.

## Waiting on the server (no code needed)

- [ ] **jsh_tasking 1.0 first run.** Needs an empty dedicated channel (first
  start clears it), `admins` and `pilot_roles` filled in, and Manage Permissions
  for `read_only`. Check: buttons still answer after a bot restart; the
  Monday 19:00Z ping and Thursday reminder fire once each.

- [ ] **jsh_tasking 1.2 on the server.** Check against a real Discord: the
  Friday/Sunday posts' `discord_event` times (and that a recurring event's
  start really moves on after an occurrence), the two-step Submit flow, and
  that the 1.1 message is redrawn with the new buttons after the upgrade.
  `tests/tasking_e2e_check.py` covers all of it with stubs only.

- [ ] **Release notes for the merges since v0.20.0** (#64–#73: jsh_logistics,
  jsh_credits streaks, rank-up cards, jsh_airport timeouts, battlegroundbridge
  1.9–1.13). Tag and release by hand.
- [ ] **battlegroundbridge 1.13 live check** after updating: restart the bot
  (log should say it migrated to 1.13), place a website report named `SA-11`,
  and check a ring appears within ~15 s, follows a move, goes on rename, and
  stays gone when deleted by hand.
- [ ] **Drop the Battleground move backups** once the NA move is confirmed:
  `bg_geometry2_backup_20261130`, `bg_missions_…`, `bg_task_…`,
  `bgb_items_…`, `bgb_sessions_backup_20261130`.

## Open — needs a decision

- [ ] **awardautomation across two servers.** A rule's `server:` takes one
  name; `scope: campaign` counts every server in `campaign_id`. If two servers
  but not the whole campaign are wanted, make `server:` accept a list (single
  name keeps working). Needs: which rule, which two servers.

## Open — not in this repo

- [ ] **Supercarrier deck crew breaks on Foothold Sinai** (dcs.log 2026-12-03).
  The mission's ship persistence (`[SurfacePersistence]` /
  `[CarrierNavigation]`) respawns CVN-72 ~80 s after load; DCS logs a second
  "Deck crew created" and "Adding airbase CVN-72". Script-respawned
  Supercarriers get a crew that misbehaves. Fix in the mission script:
  re-route carriers, never respawn them. Also: CVN-72, CVN-74 and Tarawa are
  all sent to `CVN72_AREA_EGYPT` — give each its own area. Confirm by loading
  with the carrier restore off and launching from CVN-72.
- [ ] **DCSBattleground never tells open pages about deletions**, and its
  frontend keeps the map in `localStorage` (`saved-data-<server>`) and
  restores it on reload while the mission session is unchanged. Stale copies
  survive a reload and cookie clearing; clearing site data or a private window
  shows the real map. battlegroundbridge 1.12 stopped re-imports from causing
  this; a real fix is a DCSBattleground change, which we cannot ship (no
  licence) — would have to go upstream.

## Ideas, not started

- [ ] `jsh_doctor`: check for script-respawned carriers (deck crew created
  twice in one load) and for carriers sharing one route zone.
- [ ] `jsh_trapsheet`: CVN-74 (Stennis) gives no LSO grade — a DCS limit,
  not a bug; say so in `/trapsheet` output instead of silently skipping.

## Done recently (for context)

- battlegroundbridge 1.11–1.13 (#70–#73): orphan rings redrawn; mission
  drawings synced in place, not re-created; rings for website reports.
