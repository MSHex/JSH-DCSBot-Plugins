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

- [ ] **jsh_tasking 1.8 flight packages, live check.** On the Friday post:
  create a flight from each menu path (one tasking; multirole with a primary
  role; Similar and Dissimilar), join from a second account, leave as lead,
  and check the callsign drawn matches the primary role.

## Open — needs a decision

- [x] **jsh_tasking flight packages: built** in jsh_tasking 1.8. The design
  record is under [Flight packages](#planned-jsh_tasking-flight-packages-built-in-18)
  below. Not yet done: admin commands to rename a flight, move pilots or
  pre-create flights; a `/jsh doctor` check of `flights.pools`.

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

## Planned: jsh_tasking flight packages (built in 1.8)

**Goal.** Encourage coordination by grouping sign-ups into **flights of 1–4
pilots**, each with a **callsign** and its own **flight lead**, instead of one
loose list per aircraft. The flight lead **replaces** the per-tasking winglead.

**Decided (2026-12-10).**

| Question | Decision |
| --- | --- |
| More than one flight per pilot per event? | **Yes.** A pilot flying more than one module in the mission can be in a flight for each. One seat per flight. |
| Who creates flights? | **Anyone.** |
| Callsigns | **From the pool only**, no free text. How they're chosen is a yaml setting, `callsigns: random` (default, the bot draws one) or `callsigns: pick` (the creator chooses from the pool). |
| Does a 1-ship count? | **Yes, for now.** |
| Keep the winglead per tasking? | **No.** The flight lead replaces it: the Winglead button, the "Taskings / Winglead" field and `jsh_tasking_leads` go. |
| Multirole flights? | **Yes.** The creator picks the flight's tasking(s), one or several. |
| Where does the callsign come from? | The flight's **primary role**, chosen by the creator from its taskings. Similar or dissimilar makes no difference. |
| Same or mixed aircraft? | **The creator chooses**, per flight: **Similar** (every seat flies the lead's aircraft, e.g. a 4-ship of F-16s) or **Dissimilar** (any aircraft that can fly one of the taskings, e.g. F/A-18 + F-16). |

**Where it goes.** The post's "Taskings / Winglead ★" field is replaced by a
**Packages** section, one line or block per flight:

```
Packages
Weasel 1 · SEAD/DEAD
  1-1 ★ Dagger 2-2 | Red       F-16C
  1-2   Hexe 1-1 | Curse       F/A-18C
  1-3   Dagger 2-4 | Grinds    F-16C
Viper 2 · CAP/Strike
  2-1 ★ Dragon 1-1 | Goku      F/A-18C
  2-2   Dagger 1-2 | Wraith    JF-17
  (2 open)
Jolly 1 · CSAR
  1-1 ★ Horus 1-4 | Fredoflitz Mi-24P
```

Each seat shows its pilot **and that pilot's aircraft**, because a flight is
often mixed (F/A-18 + F-16). If the post runs short on space, a compact form
is one line per flight: `Weasel 1 · SEAD/DEAD · F-16C ×2, F/A-18C · ★ Red`.

The aircraft columns underneath stay as they are.

**Shape of a flight.**

- One or more **taskings** (SEAD, or CAP/Strike for a multirole flight),
  chosen by the creator, and one of them marked the **primary role**. A
  single-tasking flight's primary role is that tasking. The post shows the
  primary role first (`Saber 1 · Escort/Strike`).
- A **callsign + flight number** (`Weasel 1`); members are `Weasel 1-1` … `1-4`.
  The first digit is the flight, the second the position in it:
  - 1-1 flight lead
  - 1-2 wingman
  - 1-3 element lead
  - 1-4 element wingman
- **1–4 seats.** The pilot in seat 1 is the flight lead (★). If the lead leaves,
  seat 2 moves up.
- **Similar or dissimilar, chosen by the creator.** A **Similar** flight
  takes only the lead's aircraft type (Viper 1: four F-16Cs). A **Dissimilar**
  flight takes mixed aircraft (F/A-18 + F-16, F-15C + F-15E). The post shows
  which (`Viper 1 · CAP · F-16C only`). If the lead leaves a Similar flight,
  the next seat's aircraft is the same type anyway. Each seat
  records **which of the pilot's signed-up aircraft** it is for; joining asks
  which, if the pilot signed up with more than one. That is also how one pilot
  in two flights shows which module is in each.
- **Who can join**: in a Similar flight, the lead's aircraft only; in either
  kind, the seat's aircraft must fly **at least one** of the
  flight's taskings (`capabilities`). In a CAP/Strike package, an F-15C takes
  the CAP and an F-15E the Strike. The seat shows which part each flies only
  if it can't fly all of them (`F-15C [CAP]`).

**How pilots use it (proposal).**

- **Create a flight** (anyone):
  1. Pick the flight's tasking(s), only ones your aircraft can fly.
  2. Pick its **primary role**, one of those taskings (skipped if there's only one).
  3. **Similar** or **Dissimilar**.
  4. The callsign, by the yaml's `callsigns:` setting:
     - `random` (default): the bot draws one from the primary role's pool
       after Submit and shows it in the reply (`You lead Weasel 1`).
     - `pick`: a menu of the primary role's pool, with names already used
       in this event marked; the next free number is added. Then Submit.

  You're seat 1,
  the flight lead, with the aircraft you chose for it.
- **Join a flight**: a menu of flights with open seats that your aircraft can
  fly (a Similar flight only appears to pilots signed up with its type); join the first free seat. You can be in several flights per event
  (one seat in each), e.g. flying two modules in one mission.
- **Leave**: frees your seat; seat 2 moves up to lead. An empty flight
  disappears.
- Withdraw / Declined also remove a pilot from their flight.
- **Admins** can rename a flight's callsign, move pilots, or pre-create flights
  ("we need 2× CAP, 1× SEAD this week") that pilots fill.

**Callsigns.** Used on **SRS**, not set in the mission, so they need not
match DCS's in-mission callsign lists. Both pools are yaml tables admins can
edit; these are the defaults.

Every flight takes its callsign from the pool of its **primary role**,
chosen by its creator, whether it is Similar or Dissimilar. A rotary-wing
flight (the lead flies a helicopter) whose primary role is CAS, DEAD, Escort
or Recon uses the **Attack helicopters** pool instead. CSAR and Logistics
keep their own pools.

| Role | Callsigns | Background |
| --- | --- | --- |
| CAP | Eagle, Raptor, Hunter, Phantom, Ghostrider, Victory, Cobra, Fang, Vegas, Cylon, Bengal, Falcon | USAF F-15/F-22 and USN F-14/F-4 squadron names; Nellis air-to-air |
| Escort | Saber, Knight, Shield, Guardian, Lancer, Pistol, Razor, Spear, Bullet, Ghost, Banshee, Bobcat | Nellis / Red Flag strike escorts |
| SEAD | Weasel, Wild, Stinger, Venom, Brat, Harley, Psycho, Tiger, Ringo, Sluggo, Tron, Zapper | USAF Wild Weasel, Nellis SEAD and EW |
| DEAD | Reaper, Hammer, Maul, Anvil, Axe, Brutus, Havoc, Doom, Crunch, Digger | Strike and JTAC names |
| Strike | Iron, Raider, Rocket, Brick, Dice, Pecos, Gamble, Sword, Dude, Chief, Thunder, Bolt | USAF F-15E (Dude, Rocket, Chief), Red Flag interdiction |
| CAS | Hawg, Boar, Tusk, Cannon, Bronco, Duster, Warthog, Devil, Bulldog, Death, Cuda | USAF A-10; USMC attack squadrons (Devil, Bulldog) |
| Recon / FAC | Nail, Covey, Misty, Snoop, Hoover, Topcat, Pinyon, Argus, Aspen, Cobalt | USAF forward air controllers (Nail, Covey, Misty); RC-135 / U-2 |
| Logistics | Herky, Reach, Boxcar, Atlas, Hook, Pegasus, Workhorse, Mover, Outlaw, Summit, Camel, Wombat | USAF airlift (Reach, Herky); CH-47 (Hook); USMC assault support |
| CSAR | Jolly, Pedro, Sandy, King, Kingfish, Dustoff, Fever, Tarzan, Angel, Pararescue | USAF rescue (Jolly, Pedro, King, Sandy); US Army medevac (Dustoff) |
| Attack helicopters | Apache, Gunslinger, Palehorse, Gunfighter, Scarface, Vengeance, Mongoose, Crazyhorse, Bootleg, Sioux | US Army AH-64; USMC light attack (Gunfighter, Scarface, Vengeance) |
| GCI (support) | Red Crown, Chalice, Disco, Bandsaw, Sentry, Goliath, Showtime, Baron, Scout, Checkmate, Backstop, Watchdog | USN "Red Crown" GCI; E-3 AWACS names other than DCS's AI ones |

The "Background" column says where a name comes from, as traditional and
widely-known callsigns and unit nicknames. It is not a claim about which unit
flies under it today. 123 names, no duplicates across roles, checked against
the screened-out list below.

**Screened out** of every pool:

- **Brevity words**, which would be mistaken for a call on SRS: Joker, Bingo,
  Buster, Magnum, Rifle, Pickle, Winchester, Splash, Fox, Bogey, Bandit.
- **JSH's own squadron names**: Dagger, Dragon, Rhino, Horus, Spooky.
- **AI AWACS callsigns**: Overlord, Magic, Wizard, Focus, Darkstar. JSH's
  AWACS are AI, so a player GCI must never share their names on the radio.
  Tankers are AI, not players, so there is no tanker pool. Other DCS
  callsigns (Viper, Hawg, …) stay: there are no blue AI flights for CAP,
  SEAD, CAS and the like.
- **Crude ones** (some real callsigns are).

**Setting.**

```yaml
DEFAULT:
  flights:
    callsigns: random   # random (default) | pick
```

Either way the name comes from the primary role's pool, so both pools and
screening apply unchanged. With `pick`, a name another flight in the event
already uses still works, getting the next number (`Weasel 2`).

**The draw** (`random`). A random name from the primary role's pool that no other flight
in this event uses yet, numbered 1 (`Weasel 1`). Once every name in the pool
is taken, a random name again with the next free number (`Weasel 2`), so it
never runs out and needs no fallback list. The callsign is fixed once drawn:
editing the flight's taskings later does not re-draw it. Draw and save in one
statement, under the `UNIQUE (week, event, callsign, number)` constraint, so
two pilots creating flights at the same moment can't get the same callsign;
on a clash, draw again.

**Element convention for dissimilar four-ships.** Fill seats so each element
flies one type where possible: 1-1/1-2 F/A-18C, 1-3/1-4 F-16C. Element leads
then fly the same jet as their wingmen.

**Data.** New table `jsh_tasking_flights (week, event, flight_id, taskings
TEXT[], primary_role, callsign, number, same_type BOOLEAN, created_by)` with `UNIQUE (week, event, callsign,
number)`, and `jsh_tasking_flight_seats (week, event, flight_id, seat 1–4,
discord_id)` with `UNIQUE (flight_id, discord_id)` (one seat per flight; a
pilot may hold seats in several flights). Each seat stores its
`aircraft` (one of the pilot's signed-up aircraft). These replace `jsh_tasking_leads`, since the lead is seat 1. Both are
per week and event and cleared at the reset like sign-ups, with seats
cascading from `jsh_tasking_pilots`.

**Discord limits to design around.**

- One embed field holds 1,024 characters: about 8–10 flights in one
  "Packages" field. Past that, split across two fields or drop the member
  names to a count.
- Pilots can't type into the post. Create, join and leave go through buttons
  and private menus with Submit, as sign-ups do.

**Still to settle while building.**

- What a flight shows when its members' aircraft no longer fit its taskings
  (a pilot changed aircraft after joining). Suggest: they stay, marked ⚠️.
- Callsigns for a tasking not in the pool table: fall back to DCS's default
  set (Enfield, Springfield, Uzi, Colt, Dodge, Ford, Chevy, Pontiac).

**References.**
[DCS enum callsigns (Hoggit)](https://wiki.hoggitworld.com/view/DCS_enum_callsigns) —
the names DCS assigns per aircraft (Enfield…Pontiac; Hawg/Boar/Pig/Tusk;
Viper…Jedi; Hornet…Snake; Dude…Tahoe; AWACS Overlord…Darkstar; tankers
Texaco/Arco/Shell; JTAC Axeman…Badger) and the NATO `name flight-position`
format.
[Nellis callsigns (Dreamland Resort)](https://www.dreamlandresort.com/info/callsigns.html) —
real exercise callsigns by unit, sorted by role in the pools above.
[Military callsigns (Henney)](https://henney.com/chm/callsign.htm) — a large
list, mostly routing codes; a few rescue, helicopter and airlift names.
[Military callsigns (c-aviation)](https://c-aviation.net/military-callsigns/) —
tanker and transport names (Exxon, Herky, Reach, Ascot).

## Ideas, not started

- [ ] `jsh_doctor`: check for script-respawned carriers (deck crew created
  twice in one load) and for carriers sharing one route zone.
- [ ] `jsh_trapsheet`: CVN-74 (Stennis) gives no LSO grade — a DCS limit,
  not a bug; say so in `/trapsheet` output instead of silently skipping.

## Done recently (for context)

- battlegroundbridge 1.11–1.13 (#70–#73): orphan rings redrawn; mission
  drawings synced in place, not re-created; rings for website reports.
