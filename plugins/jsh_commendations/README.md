# JSH Commendations 1.0 — generals vote on commendations

Anyone (or `nominator_roles`) suggests a pilot for something exceptional in the
dynamic campaign. The **generals**, O-8 to O-11, vote Yay or Nay on it in their
channel. A commendation takes **three** unanimous votes within **30 days** of
the first one; then the bot tells the generals' chat that the pilot should
receive it.

1. `/commend pilot @pilot reason` posts the suggestion in `vote_channel`, with
   Yay / Nay buttons, and pings the general roles.
2. **Only generals can vote, and never the person who suggested it** (or the
   pilot, if a general is nominated). A general can change their vote while it
   is open.
3. **It must be unanimous.** One nay rejects it immediately. Every eligible
   general voting yay passes it immediately. After `vote_hours` (72) with
   nobody against, it passes with at least `min_votes` (2) yays; with
   `require_all: true`, only if every general voted.
4. A passed vote is a **strike**. The first one starts a 30-day run; strikes 2
   and 3 must come before it ends. Miss it and the count **resets**: the next
   passed vote is strike 1 of a new run.
5. On strike 3 the bot posts in `notify_channel` (or `vote_channel`):
   *"@pilot should receive a commendation. They were voted in 3 times within 30
   days"*, listing each date, reason and who suggested it. The run then starts
   again from zero.

One open vote per pilot at a time. The bot does not grant a medal itself:
awarding it stays with the generals (for example with the Logbook's `/award`).

## Discord Commands

| Command           | Parameter        | Role          | Description                                                        |
|-------------------|------------------|---------------|--------------------------------------------------------------------|
| /commend pilot    | pilot reason     | any\*         | Suggest a pilot for a commendation; posts the vote.                |
| /commend status   | pilot            | any           | The pilot's strikes in their current run and when it runs out.     |
| /commend withdraw | number           | nominator, Admin, DCS Admin | Withdraw an open vote.                               |

\* or `nominator_roles`. Votes are cast with the buttons, by `voter_roles` only.

## Configuration

`config/plugins/jsh_commendations.yaml` on the master node, `DEFAULT` only:

```yaml
DEFAULT:
  vote_channel: 123456789012345678      # the generals' chat
  voter_roles:
    - Major General (O-8)
    - Lieutenant General (O-9)
    - General (O-10)
    - General of the Air Force (O-11)
  vote_hours: 72
  min_votes: 2
  require_all: false
  strikes: 3
  window_days: 30
```

Add `jsh_commendations` to `opt_plugins` in `main.yaml`. The bot needs to see
and post in `vote_channel`, and the Server Members intent, to know who holds
the general roles.

## Tables

`jsh_commend_nominations` (each suggestion and its result),
`jsh_commend_votes` (one row per general per vote, cascading from its
nomination) and `jsh_commend_runs` (a pilot's current run; deleted when it
completes or lapses). Members are stored by Discord ID.
