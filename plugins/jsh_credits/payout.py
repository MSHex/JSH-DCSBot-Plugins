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
