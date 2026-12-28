"""APScheduler jobs and catching up after the laptop was off or asleep."""

from __future__ import annotations

import logging
from datetime import datetime, time, timedelta
from typing import Awaitable, Callable, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select

from .alerts import in_quiet_hours
from .config import Settings
from .db import Report, Source, get_time_state
from .reports import period_for
from .service import Service

log = logging.getLogger(__name__)
Deliver = Callable[[], Awaitable[None]]


def last_poll_time(settings: Settings, now: datetime) -> datetime:
    """The most recent moment a poll should have run."""
    local = now.astimezone(settings.tz)
    moments = [datetime.combine(local.date() - timedelta(days=back), at, settings.tz)
               for back in (0, 1) for at in settings.poll_times]
    return max(moment for moment in moments if moment <= now)


def poll_missed(service: Service) -> bool:
    now = service.clock()
    with service.db.session() as session:
        last = get_time_state(session, "last_poll_at")
        if last is None:
            return session.scalar(select(Source.id).where(Source.active.is_(True)).limit(1)) is not None
    return last < last_poll_time(service.settings, now)


def missed_reports(service: Service) -> list[str]:
    """Scheduled reports whose time passed today without a report being made."""
    settings, now = service.settings, service.clock()
    local = now.astimezone(settings.tz)

    def passed(at: Optional[time]) -> bool:
        return at is not None and local.time() >= at

    due = []
    if passed(settings.daily_report):
        due.append("daily")
    weekly, monthly = settings.weekly_report, settings.monthly_report
    if weekly and local.weekday() == weekly.weekday and passed(weekly.at):
        due.append("weekly")
    if monthly and local.day == monthly.day and passed(monthly.at):
        due.append("monthly")
    missed = []
    with service.db.session() as session:
        if session.scalar(select(Source.id).where(Source.active.is_(True)).limit(1)) is None:
            return []
        for kind in due:
            _, end = period_for(kind, now, settings)
            if session.scalar(select(Report.id).where(
                    Report.kind == kind, Report.scheduled.is_(True), Report.period_end == end).limit(1)) is None:
                missed.append(kind)
    return missed


async def run_cycle(service: Service, deliver: Deliver, propose: Deliver) -> None:
    await service.cycle()
    await deliver()
    if not in_quiet_hours(service.settings, service.clock()):
        await propose()


async def run_reports(service: Service, deliver: Deliver) -> None:
    """Make every report that is due. Used by the jobs and at start-up, so none is made twice."""
    async with service.schedule_lock:
        for kind in missed_reports(service):
            try:
                await service.report(kind, scheduled=True)
            except Exception as exc:
                log.exception("Report failed")
                service.health.error("report", f"{kind}: {type(exc).__name__}")
    await deliver()


async def catch_up(service: Service, deliver: Deliver, propose: Deliver) -> None:
    """At start-up: run one missed check and today's missed reports."""
    if poll_missed(service):
        await run_cycle(service, deliver, propose)
    await run_reports(service, deliver)


def build_scheduler(service: Service, deliver: Deliver, propose: Deliver) -> AsyncIOScheduler:
    settings = service.settings
    # After sleep a late job still runs, but only once.
    scheduler = AsyncIOScheduler(
        timezone=settings.tz, job_defaults={"coalesce": True, "misfire_grace_time": None, "max_instances": 1})
    for at in settings.poll_times:
        scheduler.add_job(run_cycle, CronTrigger(hour=at.hour, minute=at.minute, timezone=settings.tz),
                          args=[service, deliver, propose], id=f"poll-{at:%H%M}")

    def report_job(name: str, at: time) -> None:
        scheduler.add_job(run_reports, CronTrigger(hour=at.hour, minute=at.minute, timezone=settings.tz),
                          args=[service, deliver], id=name)

    # One job per distinct moment: run_reports makes everything due at that time.
    moments = set()
    if settings.daily_report:
        moments.add(settings.daily_report)
        report_job("report-daily", settings.daily_report)
    if settings.weekly_report and settings.weekly_report.at not in moments:
        moments.add(settings.weekly_report.at)
        report_job("report-weekly", settings.weekly_report.at)
    if settings.monthly_report and settings.monthly_report.at not in moments:
        report_job("report-monthly", settings.monthly_report.at)
    scheduler.add_job(deliver, "interval", minutes=1, id="deliver")
    return scheduler
