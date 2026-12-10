from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from apscheduler.schedulers.background import BackgroundScheduler  # type: ignore[import-untyped]
from fastapi import FastAPI

from app.core.config import get_settings
from app.modules.reservations.jobs import run_reservation_jobs

# Cât de des caută jobul rezervările fără check-in în termen, terminate sau de reamintit.
RESERVATION_CHECK_SECONDS = 60


def create_reservation_scheduler() -> BackgroundScheduler:
    """Planificatorul cu jobul rezervărilor: anulări automate și remindere (nepornit)."""
    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        run_reservation_jobs,
        "interval",
        seconds=RESERVATION_CHECK_SECONDS,
        id="reservation-status",
        max_instances=1,
        coalesce=True,
    )
    return scheduler


@asynccontextmanager
async def reservation_jobs_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Pornește jobul rezervărilor cât rulează aplicația, dacă e pornit din configurare."""
    if not get_settings().reservation_jobs_enabled:
        yield
        return
    scheduler = create_reservation_scheduler()
    scheduler.start()
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)
