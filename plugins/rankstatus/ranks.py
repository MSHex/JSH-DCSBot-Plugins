import math
from collections.abc import Iterable, Mapping
from typing import Any


def meets_achievement(achievement: dict[str, Any], credits: int, playtime: float) -> bool:
    """Return whether credits and playtime satisfy an achievement definition."""
    credit_requirement_met = 'credits' in achievement and credits >= achievement['credits']
    playtime_requirement_met = 'playtime' in achievement and playtime >= achievement['playtime']

    if achievement.get('combined'):
        return credit_requirement_met and playtime_requirement_met
    return credit_requirement_met or playtime_requirement_met


def get_rank_progress(achievements: list[dict[str, Any]], credits: int,
                      playtime: float) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return the current and next achievement using CreditSystem's role-assignment order."""
    ordered = sorted(
        achievements,
        key=lambda achievement: achievement['credits']
        if 'credits' in achievement else achievement['playtime']
    )

    current_index = None
    for index, achievement in enumerate(ordered):
        if meets_achievement(achievement, credits, playtime):
            current_index = index

    if current_index is None:
        return None, ordered[0] if ordered else None
    if current_index == len(ordered) - 1:
        return ordered[current_index], None
    return ordered[current_index], ordered[current_index + 1]


def format_playtime(hours: float, *, round_up: bool = False) -> str:
    """Format decimal hours without rounding a player into a rank early."""
    total_minutes = max(0, math.ceil(hours * 60) if round_up else math.floor(hours * 60))
    full_hours, minutes = divmod(total_minutes, 60)
    if full_hours and minutes:
        return f"{full_hours}h {minutes}m"
    if full_hours:
        return f"{full_hours}h"
    return f"{minutes}m"


BAR_FULL, BAR_EMPTY = '▰', '▱'
#: A blank line under a field: an empty line alone is trimmed by Discord, a
#: zero-width space is not.
SPACER = '\n\u200b'


#: DCS unit type -> the name pilots use. Anything not listed is shown as DCS
#: names it.
AIRFRAME_NAMES = {
    'A-10A': 'A-10A', 'A-10C': 'A-10C', 'A-10C_2': 'A-10C II', 'A-4E-C': 'A-4E',
    'AH-64D_BLK_II': 'AH-64D', 'AJS37': 'AJS-37', 'AV8BNA': 'AV-8B', 'Bf-109K-4': 'Bf 109 K-4',
    'C-101CC': 'C-101CC', 'C-130J-30': 'C-130J', 'CH-47Fbl1': 'CH-47F', 'F-14A-135-GR': 'F-14A',
    'F-14B': 'F-14B', 'F-15C': 'F-15C', 'F-15ESE': 'F-15E', 'F-16C_50': 'F-16C', 'F-4E-45MC': 'F-4E',
    'F-5E-3': 'F-5E', 'F-86F Sabre': 'F-86F', 'FA-18C_hornet': 'F/A-18C', 'FW-190A8': 'Fw 190 A-8',
    'FW-190D9': 'Fw 190 D-9', 'J-11A': 'J-11A', 'JF-17': 'JF-17', 'Ka-50': 'Ka-50', 'Ka-50_3': 'Ka-50 III',
    'L-39C': 'L-39C', 'L-39ZA': 'L-39ZA', 'M-2000C': 'M-2000C', 'MB-339A': 'MB-339A',
    'Mi-24P': 'Mi-24P', 'Mi-8MT': 'Mi-8MTV2', 'MiG-15bis': 'MiG-15bis', 'MiG-19P': 'MiG-19P',
    'MiG-21Bis': 'MiG-21bis', 'MiG-29A': 'MiG-29A', 'MiG-29G': 'MiG-29G', 'MiG-29S': 'MiG-29S',
    'Mirage-F1CE': 'Mirage F1CE', 'Mirage-F1EE': 'Mirage F1EE', 'MosquitoFBMkVI': 'Mosquito FB VI',
    'OH58D': 'OH-58D', 'P-47D-30': 'P-47D', 'P-51D': 'P-51D', 'P-51D-30-NA': 'P-51D',
    'SA342L': 'SA342L Gazelle', 'SA342M': 'SA342M Gazelle', 'SpitfireLFMkIX': 'Spitfire LF Mk IX',
    'Su-25': 'Su-25', 'Su-25T': 'Su-25T', 'Su-27': 'Su-27', 'Su-33': 'Su-33', 'UH-1H': 'UH-1H',
    'Yak-52': 'Yak-52',
}


def airframe_name(unit_type: str) -> str:
    """'FA-18C_hornet' -> 'F/A-18C'; an unknown type is returned unchanged."""
    return AIRFRAME_NAMES.get(unit_type, unit_type)


def progress_bar(current: float, required: float, width: int = 10) -> str:
    """'▰▰▰▰▰▰▱▱▱▱ 67%'. Rounds down, so the bar is full only once the
    requirement is met, never at 99.6%."""
    if not required or required <= 0:
        return BAR_FULL * width + ' 100%'
    ratio = min(1.0, max(0.0, float(current) / float(required)))
    filled = math.floor(ratio * width)
    return f"{BAR_FULL * filled}{BAR_EMPTY * (width - filled)} {math.floor(ratio * 100)}%"


def calculate_kd_ratio(kills: int, deaths: int) -> float:
    """Match DCSServerBot's existing zero-death K/D convention."""
    return kills / deaths if deaths > 0 else float(kills)


def format_decimal(value: float, precision: int = 2) -> str:
    """Format a decimal value without unnecessary trailing zeroes."""
    return f"{value:.{precision}f}".rstrip('0').rstrip('.')


def calculate_matching_credit_loss(rows: Iterable[Mapping[str, Any]], reasons: Iterable[str]) -> int:
    """Return actual credit deductions whose audit remark contains an FK reason."""
    normalized_reasons = {reason.strip().casefold() for reason in reasons if reason and reason.strip()}
    if not normalized_reasons:
        return 0

    total = 0
    for row in rows:
        remark = str(row.get('remark') or '').casefold()
        if any(reason in remark for reason in normalized_reasons):
            total += max(0, int(row.get('old_points') or 0) - int(row.get('new_points') or 0))
    return total
