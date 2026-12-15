"""Stable, positive-only jitter for periodic background work.

The persisted task ID/creation time and last attempt anchor a cycle. Deriving
its fraction from those values means polling and restarts never re-roll it.
This schedules work only; account risk gates still decide whether it may run.
"""
from __future__ import annotations

import hashlib
import math
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo


SCHEDULE_MODES = frozenset({"always", "workday_0830_1500"})


def _schedule_tz():
    tz_name = (os.environ.get("TZ") or "").strip() or "Asia/Shanghai"
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return timezone(timedelta(hours=8))


def _next_workday_0830_local(local_dt: datetime) -> datetime:
    """返回 >= local_dt 且落在周一至周五 [08:30:00, 15:00:00) 内的最早本地时间。"""
    for day_offset in range(0, 8):
        cand_date = (local_dt + timedelta(days=day_offset)).date()
        if cand_date.weekday() >= 5:  # 周六=5, 周日=6
            continue
        start = datetime(
            cand_date.year, cand_date.month, cand_date.day,
            8, 30, 0, tzinfo=local_dt.tzinfo,
        )
        end = datetime(
            cand_date.year, cand_date.month, cand_date.day,
            15, 0, 0, tzinfo=local_dt.tzinfo,
        )
        if day_offset == 0:
            if local_dt < start:
                return start
            if start <= local_dt < end:
                return local_dt
        else:
            return start
    return local_dt


def align_to_schedule_window(
    deadline_utc: datetime | None,
    schedule_mode: str | None,
    *,
    now_utc: datetime | None = None,
) -> datetime | None:
    """将无时区 UTC 调度截止时间对齐到任务允许的运行时段（默认不限制）。"""
    mode = str(schedule_mode or "always").strip().lower()
    if mode != "workday_0830_1500":
        return deadline_utc
    tz = _schedule_tz()
    now_ref = now_utc or datetime.utcnow()
    if now_ref.tzinfo is not None:
        now_ref = now_ref.astimezone(timezone.utc).replace(tzinfo=None)
    effective_utc = (
        deadline_utc
        if (deadline_utc is not None and deadline_utc > now_ref)
        else now_ref
    )
    local_eff = effective_utc.replace(tzinfo=timezone.utc).astimezone(tz)
    aligned_local = _next_workday_0830_local(local_eff)
    if aligned_local == local_eff:
        return deadline_utc
    return aligned_local.astimezone(timezone.utc).replace(tzinfo=None)


def bounded_ratio(value: float) -> float:
    ratio = float(value)
    return min(1.0, max(0.0, ratio)) if math.isfinite(ratio) else 0.0


def periodic_deadline(last_at: datetime | None, interval_seconds: float, *,
                      key: str, jitter: float, created_at: datetime | None = None,
                      first_spread_seconds: float = 0) -> datetime | None:
    """Return a cycle's earliest automatic run, never before its base interval.

    First-run spreading applies only to newly created periodic tasks, not user
    publication appointments. A missing historical creation time stays due.
    """
    anchor = last_at or created_at
    if anchor is None:
        return None
    seed = f"{key}|{created_at.isoformat() if created_at else ''}|{anchor.isoformat()}"
    fraction = int.from_bytes(hashlib.sha256(seed.encode("utf-8")).digest()[:8], "big") / 2**64
    if last_at is None:
        delay = max(0.0, float(first_spread_seconds)) * fraction
    else:
        base = max(0.0, float(interval_seconds))
        delay = base * (1.0 + bounded_ratio(jitter) * fraction)
    return anchor + timedelta(seconds=delay)


def row_deadline(row, cfg, *, kind: str, now_utc: datetime | None = None) -> datetime | None:
    """One calculation shared by the scheduler and its next-run UI."""
    if not row.enabled:
        return None
    last_at = row.last_run_at if kind == "comment_rule" else row.last_scan_at
    interval = row.interval_seconds
    if kind == "danmaku" and not interval:
        interval = cfg.engine.scan_interval_seconds
    rc = getattr(cfg, "risk_control", None)
    jitter_on = bool(
        rc is not None
        and getattr(rc, "enabled", False)
        and getattr(rc, "jitter_enabled", True)
    )
    deadline = periodic_deadline(
        last_at, interval, key=f"{kind}:{row.id}", created_at=row.created_at,
        jitter=cfg.engine.scan_jitter if jitter_on else 0.0,
        first_spread_seconds=cfg.engine.initial_scan_spread_seconds if jitter_on else 0)
    return align_to_schedule_window(
        deadline,
        getattr(row, "schedule_mode", "always"),
        now_utc=now_utc,
    )
