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

- [ ] **Publish v0.22.0.** Notes are written (everything since v0.21.0, with
  the config changes needed before upgrading); tag and release by hand. Also
  delete or re-create tag `v2026.10.06`, whose tagger is a personal email.
- [ ] **battlegroundbridge 1.13 live check** after updating: restart the bot
  (log should say it migrated to 1.13), place a website report named `SA-11`,
  and check a ring appears within ~15 s, follows a move, goes on rename, and
  stays gone when deleted by hand.
- [ ] **Drop the Battleground move backups** once the NA move is confirmed:
  `bg_geometry2_backup_20261130`, `bg_missions_…`, `bg_task_…`,
  `bgb_items_…`, `bgb_sessions_backup_20261130`.

## Open — needs a decision

- [ ] **jsh_tasking flight packages.** Planned, not started; see
  [Planned: flight packages](#planned-jsh_tasking-flight-packages) below. Open
  questions are listed there.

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

## Planned: jsh_tasking flight packages

**Goal.** Encourage coordination by grouping sign-ups into **flights of 1–4
pilots**, each with a **callsign** and its own **flight lead**, instead of one
loose list per aircraft. A winglead then means something: the lead of a real
two- or four-ship.

**Where it goes.** The post's "Taskings / Winglead ★" field is replaced by a
**Packages** section, one line or block per flight:

```
Packages
Weasel 1  SEAD   F-16C ×2    ★ Dagger 2-2 | Red · Dagger 2-4 | Grinds
Hawg 1    CAS    A-10C II ×1 ★ Hexe 1-1 | Curse · (3 open)
Jolly 1   CSAR   Mi-24P ×1   ★ Horus 1-4 | Fredoflitz
```

The aircraft columns underneath stay as they are.

**Shape of a flight.**

- A **tasking** (SEAD, CAS, …): the flight's role.
- A **callsign + flight number** (`Weasel 1`); members are `Weasel 1-1` … `1-4`.
  The first digit is the flight, the second the position in it:
  - 1-1 flight lead
  - 1-2 wingman
  - 1-3 element lead
  - 1-4 element wingman
- **1–4 seats.** The pilot in seat 1 is the flight lead (★). If the lead leaves,
  seat 2 moves up.
- **Aircraft**: whatever each member signed up with. A flight may be mixed
  (an F-16 and an F/A-18 on one SEAD flight); `capabilities` still decides who
  can join a tasking.

**How pilots use it (proposal).**

- **Create a flight**: pick a tasking you're flying, and the bot proposes the
  next free callsign for that role (`Weasel 1`, then `Weasel 2`). You're seat 1.
- **Join a flight**: a menu of flights with open seats, filtered to taskings
  your aircraft can fly; join the first free seat.
- **Leave**: frees your seat. An empty flight disappears.
- Withdraw / Declined also remove a pilot from their flight.
- **Admins** can rename a flight's callsign, move pilots, or pre-create flights
  ("we need 2× CAP, 1× SEAD this week") that pilots fill.

**Callsigns per role.** A yaml table, with a default from DCS's own callsign
list for the aircraft where it fits:

| Role | Callsigns (default pool) | From |
| --- | --- | --- |
| CAP / Escort | Viper, Hornet, Saber, Panther, Wolf, Cowboy | DCS F-16 / F/A-18 names |
| SEAD / DEAD | Weasel, Venom, Python, Rattler, Sting | DCS F-16 / F/A-18 names |
| Strike | Dude, Sniper, Rage, Hammer, Iron, Raider | DCS F-15E names, Nellis |
| CAS | Hawg, Boar, Tusk, Pig, Sandy | DCS A-10 names |
| Recon | Snoop, Ferret, Pointer, Eyeball | Nellis / DCS JTAC names |
| CSAR | Jolly, Pedro, Sandy, King, Dustoff | USAF rescue |
| Logistics | Heavy, Cargo, Trash, Ascot | DCS transport names |
| Attack helicopters | Apache, Gunslinger, Palehorse, Crow | DCS AH-64 names |
| GCI / AWACS (support) | Overlord, Magic, Wizard, Focus, Darkstar | DCS AWACS names |
| Tanker (if added) | Texaco, Arco, Shell | DCS tanker names |

Matching DCS's names means the callsign on the board can be the one set in
the mission's flight, so a pilot hears the same name on the radio.

**Data.** New table `jsh_tasking_flights (week, event, flight_id, tasking,
callsign, number, created_by)` and `jsh_tasking_flight_seats (week, event,
flight_id, seat 1–4, discord_id)`. These replace `jsh_tasking_leads`, since the
lead is seat 1. Both are per week and event, cleared at the reset like
sign-ups.

**Discord limits to design around.**

- One embed field holds 1,024 characters: about 8–10 flights in one
  "Packages" field. Past that, split across two fields or drop the member
  names to a count.
- Pilots can't type into the post. Create, join and leave go through buttons
  and private menus with Submit, as sign-ups do.

**Open questions (decide before building).**

1. Can a pilot be in more than one flight per event (e.g. a CAP flight, then
   a later CSAR flight)? Suggest: one flight per aircraft they signed up with.
2. Who may create flights: anyone, or admins only with pilots filling them?
3. Free-text callsigns, or only from the pool (keeps it tidy, avoids jokes)?
4. Does a flight need a minimum size before it counts (a 1-ship "flight")?
5. Keep a separate winglead per tasking, or drop it completely for flight
   leads?

**References.**
[DCS enum callsigns (Hoggit)](https://wiki.hoggitworld.com/view/DCS_enum_callsigns) —
the names DCS assigns per aircraft (Enfield…Pontiac; Hawg/Boar/Pig/Tusk;
Viper…Jedi; Hornet…Snake; Dude…Tahoe; AWACS Overlord…Darkstar; tankers
Texaco/Arco/Shell; JTAC Axeman…Badger) and the NATO `name flight-position`
format.
[Nellis callsigns (Dreamland Resort)](https://www.dreamlandresort.com/info/callsigns.html) —
real exercise callsigns by unit, for more variety.

## Ideas, not started

- [ ] `jsh_doctor`: check for script-respawned carriers (deck crew created
  twice in one load) and for carriers sharing one route zone.
- [ ] `jsh_trapsheet`: CVN-74 (Stennis) gives no LSO grade — a DCS limit,
  not a bug; say so in `/trapsheet` output instead of silently skipping.

## Done recently (for context)

- battlegroundbridge 1.11–1.13 (#70–#73): orphan rings redrawn; mission
  drawings synced in place, not re-created; rings for website reports.
