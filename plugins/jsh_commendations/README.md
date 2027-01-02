# JSH Commendations 1.0 — officers suggest, generals vote, medals in order

A **Senior Officer** or **General Officer** suggests a pilot for something
exceptional at a Friday or Sunday event. **General Officers** vote on it in the
generals' chat; an **O-10 or O-11 can veto** it. When it passes, the post lists
the medals open to the pilot, and an O-10 / O-11 picks one.

1. `/commend pilot @pilot day:Friday|Sunday` opens a form: **why** they are
   being commended, and the **date** of the event (filled in with the last
   Friday or Sunday; it must be one).
2. The post in `vote_channel` shows the pilot, why, the event's date and day,
   who suggested it, the pilot's **previous commendations**, the medals they
   hold and the **available awards**, with **Yay / Nay / Abstain / Veto**.
3. **Who votes.** Only General Officers. A General who suggests it has voted
   yay by doing so; a Senior Officer who suggests it has no vote. The pilot
   never votes on their own. Votes can be changed while it is open.
4. **Passing.** More yays than nays, with at least `min_votes` (2) yays;
   abstentions count for neither. It is decided as soon as every General
   Officer has voted, otherwise when `vote_hours` (72) is up. **One veto from an
   O-10 or O-11 rejects it at once.**
5. **The medal.** Medals go in order, and each needs the one before it:

   **Air Medal → Bronze Star Medal → Distinguished Flying Cross → Silver Star → Medal of Honor**

   A pilot with none can be offered only the Air Medal; with an Air Medal, the
   Air Medal or the Bronze Star; and so on. An O-10 / O-11 picks from that list
   on the passed post, and `notify_channel` is told *"@pilot is to be awarded
   the Air Medal"*. Medals held count from the Logbook and from earlier picks.
   With `grant_award: true` the medal is also put in the Logbook.

`strikes: 3` brings back the three-strikes rule: a medal only after three
passed votes within `window_days` (30) of the first, the count resetting if
the window runs out. The default, 1, makes every passed vote earn a medal.

One open vote per pilot at a time.

## Discord Commands

| Command           | Parameter        | Role                             | Description                                              |
|-------------------|------------------|----------------------------------|----------------------------------------------------------|
| /commend pilot    | pilot day        | Senior Officers, General Officers | Opens the form; posts the vote to the generals' chat.   |
| /commend history  | pilot            | any                              | Every commendation for the pilot, medals held, available awards. |
| /commend withdraw | number           | its nominator, Admin, DCS Admin  | Withdraw an open vote.                                   |

Voting, veto and the medal pick are buttons and a menu on the post.

## Configuration

`config/plugins/jsh_commendations.yaml` on the master node, `DEFAULT` only.
See the sample for every key.

```yaml
DEFAULT:
  vote_channel: 123456789012345678      # the generals' chat
  nominator_roles: [Senior Officers, General Officers]
  voter_roles: [General Officers]
  veto_roles: [General (O-10), General of the Air Force (O-11)]
  vote_hours: 72
  min_votes: 2
  strikes: 1
```

Add `jsh_commendations` to `opt_plugins` in `main.yaml`. The bot needs to see
and post in `vote_channel`, and the Server Members intent, to know who holds
the roles. Medal names must match the Logbook's award names for held medals
to count and for `grant_award`.

## Tables

`jsh_commend_nominations` (each suggestion, its result and its medal),
`jsh_commend_votes` (one row per voter per vote, cascading from its
nomination) and `jsh_commend_runs` (a pilot's current run when `strikes` is
above 1). Members are stored by Discord ID.
