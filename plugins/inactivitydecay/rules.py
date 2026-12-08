"""Pure calendar/state policy. All timestamps are naive UTC, like DCSServerBot."""
import calendar
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from uuid import uuid4


def months_after(anchor: datetime, months: int) -> datetime:
    year, month = divmod(anchor.year * 12 + anchor.month - 1 + months, 12)
    return anchor.replace(year=year, month=month + 1,
                          day=min(anchor.day, calendar.monthrange(year, month + 1)[1]))


def reduced_balance(points: int, percent: int = 10) -> int:
    return points - max(0, points) * percent // 100


@dataclass
class State:
    episode: str
    anchor: datetime
    group: str
    grace: int
    first_due: datetime
    first_at: datetime | None = None
    count: int = 0
    paused: bool = False
    pending: bool = False
    removed: bool = False

    def dump(self):
        return {k: v.isoformat() if isinstance(v, datetime) else v
                for k, v in asdict(self).items()}

    @classmethod
    def load(cls, payload):
        data = dict(payload)
        for key in ('anchor', 'first_due', 'first_at'):
            if data.get(key):
                data[key] = datetime.fromisoformat(data[key])
        return cls(**data)


def fresh(last_seen, now, group, grace, rollout_days=0):
    return State(str(uuid4()), last_seen, group, grace,
                 max(months_after(last_seen, grace), now + timedelta(days=rollout_days)))


@dataclass
class Decision:
    state: State
    action: str
    due: datetime | None = None


def evaluate(state, *, last_seen, now, group, grace, protected=False,
             rollout_days=7, warning_days=7, final_months=6):
    # Once the zeroing transaction commits, removal is a durable operation.
    if state and (state.pending or state.removed):
        return Decision(state, 'finish_removal' if state.pending else 'removed')
    if state is None:
        state = fresh(last_seen, now, group, grace, rollout_days)
    else:
        state = replace(state)
        if group != state.group and 'entry' in (group, state.group):
            # A promotion/demotion into or out of entry status changes the policy.
            state = fresh(last_seen, now, group, grace, rollout_days)
        elif last_seen > state.anchor:
            state = fresh(last_seen, now, group, grace)
    if protected:
        state.paused = True
        return Decision(state, 'protected')
    if state.paused:
        # Leaving an exemption/leave or regaining eligibility gets a fresh grace.
        state = fresh(max(now, last_seen), now, group, grace)
    if state.group == 'entry':
        if now >= state.first_due:
            return Decision(state, 'remove_entry', state.first_due)
        if now >= state.first_due - timedelta(days=warning_days):
            return Decision(state, 'warn_entry', state.first_due)
        return Decision(state, 'waiting', state.first_due)
    if state.first_at:
        final_due = months_after(state.first_at, final_months)
        if now > final_due:
            return Decision(state, 'remove', final_due)
        due = months_after(state.first_at, state.count)
        # No extra monthly charge on the final deadline itself.
        if state.count < final_months and now >= due:
            return Decision(state, 'deduct', due)
        if now >= final_due - timedelta(days=warning_days):
            return Decision(state, 'warn_removal', final_due)
        return Decision(state, 'waiting', due)
    if now >= state.first_due:
        return Decision(state, 'deduct', state.first_due)
    if now >= state.first_due - timedelta(days=warning_days):
        return Decision(state, 'warn_first', state.first_due)
    return Decision(state, 'waiting', state.first_due)


def record_deduction(state, now):
    return replace(state, first_at=state.first_at or now, count=state.count + 1)


def primary_link(links):
    """
    The UCID to act on for a Discord member, from their `players` rows
    ({ucid, last_seen, manual}). Only verified links (manual, with a
    last_seen) count. Several UCIDs are normal -- a second PC, a reinstall --
    so the most recently seen wins, and the pilot's activity is the newest
    last_seen across all of them. None when nothing is verified.
    """
    verified = [link for link in links if link['manual'] and link['last_seen'] is not None]
    if not verified:
        return None
    newest = max(verified, key=lambda link: (link['last_seen'], link['ucid']))
    return newest['ucid'], newest['last_seen']
