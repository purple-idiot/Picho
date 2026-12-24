"""Business-calendar-aware SLA deadline calculations for PH-10.3.4.2.

All deadlines are returned as UTC-aware datetimes. Schedules are expressed in
local wall-clock time in an IANA timezone; holidays are local calendar dates.
"""
from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from uuid import UUID

import psycopg
from psycopg.rows import dict_row


UTC = timezone.utc
MAX_CALCULATION_DAYS = 3660


def _connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "picho"),
        user=os.getenv("PGUSER", "picho"),
        password=os.getenv("PGPASSWORD", ""),
        connect_timeout=3,
        row_factory=dict_row,
    )


def _zone(timezone_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, TypeError) as exc:
        raise ValueError("invalid_iana_timezone") from exc


def _localize_wall_time(day: date, wall_time: time, zone: ZoneInfo,
                        closing: bool = False) -> datetime:
    """Resolve DST gaps by moving forward; choose the later fold for closing."""
    naive = datetime.combine(day, wall_time.replace(tzinfo=None))
    fold = 1 if closing else 0
    for _ in range(181):
        candidate = naive.replace(tzinfo=zone, fold=fold)
        round_trip = candidate.astimezone(UTC).astimezone(zone).replace(tzinfo=None)
        if round_trip == naive:
            return candidate
        naive += timedelta(minutes=1)
    raise ValueError("business_hours_invalid_dst_transition")


def normalize_schedule(
    weekly_hours: Mapping[int, Sequence[tuple[time, time]]]
) -> dict[int, tuple[tuple[time, time], ...]]:
    """Validate and sort weekday intervals; weekdays use ISO Monday=0..Sunday=6."""
    normalized: dict[int, tuple[tuple[time, time], ...]] = {}
    for raw_day, intervals in weekly_hours.items():
        if not isinstance(raw_day, int) or raw_day < 0 or raw_day > 6:
            raise ValueError("invalid_weekday")
        ordered = sorted(intervals, key=lambda pair: pair[0])
        previous_close: time | None = None
        clean: list[tuple[time, time]] = []
        for opens_at, closes_at in ordered:
            if not isinstance(opens_at, time) or not isinstance(closes_at, time):
                raise ValueError("invalid_business_hours_time")
            if opens_at.tzinfo is not None or closes_at.tzinfo is not None:
                raise ValueError("business_hours_must_be_local_wall_time")
            if opens_at >= closes_at:
                raise ValueError("business_hours_interval_must_not_cross_midnight")
            if previous_close is not None and opens_at < previous_close:
                raise ValueError("business_hours_intervals_overlap")
            clean.append((opens_at, closes_at))
            previous_close = closes_at
        normalized[raw_day] = tuple(clean)
    if not any(normalized.values()):
        raise ValueError("business_calendar_has_no_open_hours")
    return normalized


def add_business_minutes(
    start_at: datetime,
    minutes: int,
    timezone_name: str,
    weekly_hours: Mapping[int, Sequence[tuple[time, time]]],
    holidays: Iterable[date] = (),
) -> datetime:
    """Add business minutes to an instant, skipping closed time and holidays.

    A start outside working hours is advanced to the next opening. Split shifts,
    weekends and local-date holidays are supported. Returns an aware UTC instant.
    """
    if start_at.tzinfo is None or start_at.utcoffset() is None:
        raise ValueError("start_at_must_be_timezone_aware")
    if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes <= 0:
        raise ValueError("business_minutes_must_be_positive_integer")
    schedule = normalize_schedule(weekly_hours)
    zone = _zone(timezone_name)
    holiday_dates = set(holidays)
    cursor = start_at.astimezone(UTC)
    remaining = minutes * 60
    local_day = cursor.astimezone(zone).date()

    for offset in range(MAX_CALCULATION_DAYS):
        day = local_day + timedelta(days=offset)
        if day in holiday_dates:
            continue
        intervals = schedule.get(day.weekday(), ())
        for opens_at, closes_at in intervals:
            opening = _localize_wall_time(day, opens_at, zone).astimezone(UTC)
            closing = _localize_wall_time(day, closes_at, zone, closing=True).astimezone(UTC)
            effective_start = max(cursor, opening)
            if effective_start >= closing:
                continue
            available = (closing - effective_start).total_seconds()
            if remaining <= available:
                return (effective_start + timedelta(seconds=remaining)).astimezone(UTC)
            remaining -= available
            cursor = closing

    raise ValueError("business_deadline_exceeds_calculation_horizon")


def load_business_calendar(calendar_id: UUID) -> dict:
    """Load an enabled calendar, its weekly intervals and holiday dates."""
    with _connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id,name,timezone FROM picho_support_business_calendars
                   WHERE id=%s AND enabled=TRUE""",
                (calendar_id,),
            )
            calendar = cursor.fetchone()
            if calendar is None:
                raise LookupError("business_calendar_not_found_or_disabled")
            cursor.execute(
                """SELECT weekday,opens_at,closes_at
                   FROM picho_support_business_hours
                   WHERE calendar_id=%s ORDER BY weekday,opens_at""",
                (calendar_id,),
            )
            rows = cursor.fetchall()
            cursor.execute(
                """SELECT holiday_date FROM picho_support_business_holidays
                   WHERE calendar_id=%s""",
                (calendar_id,),
            )
            holidays = {row["holiday_date"] for row in cursor.fetchall()}

    schedule: dict[int, list[tuple[time, time]]] = {}
    for row in rows:
        schedule.setdefault(row["weekday"], []).append(
            (row["opens_at"], row["closes_at"])
        )
    return {
        "id": str(calendar["id"]),
        "name": calendar["name"],
        "timezone": calendar["timezone"],
        "weekly_hours": normalize_schedule(schedule),
        "holidays": holidays,
    }


def business_seconds_between(
    start_at: datetime,
    end_at: datetime,
    timezone_name: str,
    weekly_hours: Mapping[int, Sequence[tuple[time, time]]],
    holidays: Iterable[date] = (),
) -> int:
    """Return working-calendar seconds in [start_at, end_at), excluding closed time."""
    if (start_at.tzinfo is None or start_at.utcoffset() is None
            or end_at.tzinfo is None or end_at.utcoffset() is None):
        raise ValueError("timestamps_must_be_timezone_aware")
    start = start_at.astimezone(UTC)
    end = end_at.astimezone(UTC)
    if end <= start:
        return 0
    schedule = normalize_schedule(weekly_hours)
    zone = _zone(timezone_name)
    holiday_dates = set(holidays)
    first_day = start.astimezone(zone).date()
    last_day = end.astimezone(zone).date()
    total = 0
    day = first_day
    while day <= last_day:
        if day not in holiday_dates:
            for opens_at, closes_at in schedule.get(day.weekday(), ()):
                opening = _localize_wall_time(day, opens_at, zone).astimezone(UTC)
                closing = _localize_wall_time(day, closes_at, zone, closing=True).astimezone(UTC)
                overlap_start = max(start, opening)
                overlap_end = min(end, closing)
                if overlap_end > overlap_start:
                    total += int((overlap_end - overlap_start).total_seconds())
        day += timedelta(days=1)
    return total


def calculate_sla_deadlines(
    start_at: datetime,
    response_target_minutes: int,
    resolution_target_minutes: int,
    calendar_id: UUID,
) -> dict[str, datetime]:
    """Calculate response and resolution deadlines using a configured calendar."""
    calendar = load_business_calendar(calendar_id)
    common = (calendar["timezone"], calendar["weekly_hours"], calendar["holidays"])
    return {
        "first_response_due_at": add_business_minutes(
            start_at, response_target_minutes, *common
        ),
        "resolution_due_at": add_business_minutes(
            start_at, resolution_target_minutes, *common
        ),
    }
