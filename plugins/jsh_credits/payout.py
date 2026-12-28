"""
How much of a sortie's pending credits a pilot keeps when it ends badly.
Pure: nothing here imports DCSServerBot.

`death_payout` is the share for every bad ending; `death_payouts` overrides it
per ending, so a self-kill can keep nothing while an ejection keeps a quarter.
"""

#: Every way jsh_credits ends a sortie short of a landing, as it names them.
ENDINGS = ('crash', 'eject', 'pilot_death', 'self_kill', 'disconnect', 'slot change')


def _norm(name: str) -> str:
    return str(name).strip().lower().replace(' ', '_').replace('-', '_')


def keep_fraction(config: dict, why: str) -> float:
    """The share kept for this ending, clamped to 0..1."""
    value = config.get('death_payout', 0.25)
    for key, v in (config.get('death_payouts') or {}).items():
        if _norm(key) == _norm(why):
            value = v
            break
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


#: Endings that come from the death itself. They arrive as a burst -- a CFIT
#: sends crash, pilot_death and self_kill, an ejection eject then crash -- in no
#: order DCS promises, so they are collected for a moment before settling.
DEATHS = ('crash', 'eject', 'pilot_death', 'self_kill')


#: Which ending names a death best, most specific first. `crash` comes with
#: nearly every death (an ejected pilot's jet still hits the ground), so it is
#: the fallback, not the answer.
PRECEDENCE = ('self_kill', 'eject', 'pilot_death', 'crash')


def settle(config: dict, endings: list[str]) -> str:
    """
    The ending a sortie is settled under, from every ending seen for it: the
    most specific death in PRECEDENCE, so a CFIT that also sent `crash` is a
    self-kill and an ejection that also sent `crash` is an ejection. With no
    death among them, the first seen.
    """
    for name in PRECEDENCE:
        if name in endings:
            return name
    return endings[0]
