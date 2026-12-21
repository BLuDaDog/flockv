# SPDX-License-Identifier: Apache-2.0
"""Lightweight zero-dependency 5-field POSIX cron expression parser and matcher."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class CronExpressionError(ValueError):
    """Raised when a workflow cron_expression is empty or invalid."""


@dataclass(frozen=True)
class ParsedCron:
    """Compiled 5-field POSIX cron schedule sets."""

    minutes: frozenset[int]
    hours: frozenset[int]
    doms: frozenset[int]
    months: frozenset[int]
    dows: frozenset[int]
    dom_wildcard: bool
    dow_wildcard: bool


def _parse_uint(token: str) -> int:
    if not token or not token.isdigit():
        raise CronExpressionError(f"Expected unsigned integer token, got '{token}'")
    return int(token)


def _parse_field(field: str, lo: int, hi: int, is_dow: bool = False) -> tuple[frozenset[int], bool]:
    if not field:
        raise CronExpressionError("Empty cron field")

    is_wild = field == "*"
    max_raw = 7 if is_dow else hi
    values: set[int] = set()

    for item in field.split(","):
        if not item:
            raise CronExpressionError(f"Empty list item in cron field '{field}'")

        slash_parts = item.split("/")
        if len(slash_parts) > 2:
            raise CronExpressionError(f"Invalid step syntax '{item}' in cron field '{field}'")

        base = slash_parts[0]
        step = 1
        if len(slash_parts) == 2:
            step = _parse_uint(slash_parts[1])
            if step <= 0:
                raise CronExpressionError(f"Cron step must be >= 1, got '{item}'")

        if base == "*":
            start, end = lo, max_raw
        elif "-" in base:
            dash_parts = base.split("-")
            if len(dash_parts) != 2:
                raise CronExpressionError(f"Invalid range '{base}' in cron field '{field}'")
            start = _parse_uint(dash_parts[0])
            end = _parse_uint(dash_parts[1])
            if start < lo or end > max_raw or start > end:
                raise CronExpressionError(
                    f"Range '{base}' out of bounds [{lo}..{max_raw}] in cron field '{field}'"
                )
        else:
            val = _parse_uint(base)
            if val < lo or val > max_raw:
                raise CronExpressionError(
                    f"Value '{val}' out of bounds [{lo}..{max_raw}] in cron field '{field}'"
                )
            start = val
            end = max_raw if len(slash_parts) == 2 else val

        for n in range(start, end + 1, step):
            values.add(n % 7 if is_dow else n)

    if not values:
        raise CronExpressionError(f"Cron field '{field}' matched no values")
    return frozenset(values), is_wild


def parse_cron_expression(expr: str) -> ParsedCron:
    """Parses a standard 5-field cron expression ('minute hour dom month dow')."""
    if not isinstance(expr, str) or not expr.strip():
        raise CronExpressionError("cron_expression must be a non-empty 5-field string")

    parts = expr.strip().split()
    if len(parts) != 5:
        raise CronExpressionError(
            f"cron_expression must have exactly 5 fields, got {len(parts)}: '{expr}'"
        )

    minutes, _ = _parse_field(parts[0], 0, 59)
    hours, _ = _parse_field(parts[1], 0, 23)
    doms, dom_wild = _parse_field(parts[2], 1, 31)
    months, _ = _parse_field(parts[3], 1, 12)
    dows, dow_wild = _parse_field(parts[4], 0, 6, is_dow=True)

    return ParsedCron(
        minutes=minutes,
        hours=hours,
        doms=doms,
        months=months,
        dows=dows,
        dom_wildcard=dom_wild,
        dow_wildcard=dow_wild,
    )


def cron_matches(expr: str, dt: datetime) -> bool:
    """Evaluates whether `dt` matches the 5-field `expr` (POSIX UTC semantics)."""
    cron = parse_cron_expression(expr)
    check_dt = dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt

    if check_dt.minute not in cron.minutes:
        return False
    if check_dt.hour not in cron.hours:
        return False
    if check_dt.month not in cron.months:
        return False

    dom_match = check_dt.day in cron.doms
    # Python weekday(): Monday=0..Sunday=6 -> POSIX cron: Sunday=0, Monday=1..Saturday=6
    cron_dow = (check_dt.weekday() + 1) % 7
    dow_match = cron_dow in cron.dows

    if not cron.dom_wildcard and not cron.dow_wildcard:
        return dom_match or dow_match
    return dom_match and dow_match


def next_cron_occurrence(
    expr: str,
    tz_name: str,
    after: datetime | None = None,
) -> datetime | None:
    """Computes the next UTC datetime matching 5-field `expr` evaluated in `tz_name` strictly after `after`."""
    cron = parse_cron_expression(expr)
    clean_tz = str(tz_name or "").strip()
    if not clean_tz:
        raise CronExpressionError("Timezone must be a non-empty IANA timezone name")
    try:
        tz = ZoneInfo(clean_tz)
    except ZoneInfoNotFoundError as exc:
        raise CronExpressionError(f"Unknown IANA timezone '{clean_tz}': {exc}") from exc

    anchor = after if after is not None else datetime.now(timezone.utc)
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    else:
        anchor = anchor.astimezone(timezone.utc)

    start_utc = anchor.replace(second=0, microsecond=0) + timedelta(minutes=1)
    start_local = start_utc.astimezone(tz)
    start_date = start_local.date()

    sorted_hours = sorted(cron.hours)
    sorted_minutes = sorted(cron.minutes)

    for day_offset in range(0, 1481):
        cur_date = start_date + timedelta(days=day_offset)
        if cur_date.month not in cron.months:
            continue

        dom_match = cur_date.day in cron.doms
        cron_dow = (cur_date.weekday() + 1) % 7
        dow_match = cron_dow in cron.dows
        if not cron.dom_wildcard and not cron.dow_wildcard:
            if not (dom_match or dow_match):
                continue
        elif not (dom_match and dow_match):
            continue

        min_hour = start_local.hour if day_offset == 0 else 0
        for hh in sorted_hours:
            if hh < min_hour:
                continue
            min_minute = start_local.minute if (day_offset == 0 and hh == min_hour) else 0
            for mm in sorted_minutes:
                if mm < min_minute:
                    continue
                for fold in (0, 1):
                    local_dt = datetime(
                        cur_date.year, cur_date.month, cur_date.day, hh, mm, tzinfo=tz, fold=fold
                    )
                    utc_dt = local_dt.astimezone(timezone.utc)
                    rt_local = utc_dt.astimezone(tz)
                    if (
                        rt_local.date() != cur_date
                        or rt_local.hour != hh
                        or rt_local.minute != mm
                    ):
                        break
                    if utc_dt >= start_utc:
                        return utc_dt
                    fold_other = datetime(
                        cur_date.year, cur_date.month, cur_date.day, hh, mm, tzinfo=tz, fold=1
                    )
                    if local_dt.utcoffset() == fold_other.utcoffset():
                        break

    return None
