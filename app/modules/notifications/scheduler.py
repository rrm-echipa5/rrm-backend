from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from apscheduler.schedulers.background import BackgroundScheduler  # type: ignore[import-untyped]
from fastapi import FastAPI

from app.modules.notifications.email import get_email_sender
from app.modules.notifications.outbox import retry_pending_emails

# Cât de des caută jobul e-mailurile a căror pauză de reîncercare a trecut.
RETRY_CHECK_SECONDS = 60


def create_email_retry_scheduler() -> BackgroundScheduler:
    """Planificatorul cu jobul de reîncercare a e-mailurilor netrimise (nepornit)."""
    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        retry_pending_emails,
        "interval",
        seconds=RETRY_CHECK_SECONDS,
        id="email-retry",
        max_instances=1,
        coalesce=True,
    )
    return scheduler


@asynccontextmanager
async def email_retry_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Pornește jobul de reîncercare cât rulează aplicația, dacă e configurat SMTP."""
    if get_email_sender() is None:
        yield
        return
    scheduler = create_email_retry_scheduler()
    scheduler.start()
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)
