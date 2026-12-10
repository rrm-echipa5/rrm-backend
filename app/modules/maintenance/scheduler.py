"""Job-ul care pornește și încheie blocările de mentenanță la timp (KAN-97)."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from apscheduler.schedulers.background import BackgroundScheduler  # type: ignore[import-untyped]
from fastapi import FastAPI
from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.modules.maintenance.repository import MaintenanceRepository
from app.modules.maintenance.schemas import MaintenanceStatus
from app.modules.maintenance.service import finish_block
from app.modules.resources.models import Resource
from app.modules.resources.schemas import ResourceStatus

logger = logging.getLogger(__name__)

# Cât de des verifică job-ul blocările care încep sau se încheie.
MAINTENANCE_CHECK_SECONDS = 60


def apply_due_transitions(session: Session, now: datetime) -> int:
    """Trece blocările scadente în `ACTIVE` sau `ENDED` și schimbă starea resursei.

    La început, resursa trece în `MAINTENANCE` (sau `FAULTY`, fără dată de sfârșit); la sfârșit,
    revine în `ACTIVE`, dacă nu are altă blocare în curs. O blocare programată al cărei interval
    a trecut cât serverul era oprit trece direct în `ENDED`. Întoarce numărul de blocări schimbate.
    """
    repository = MaintenanceRepository(session)
    blocks = repository.find_due_transitions(now)
    for block in blocks:
        resource = session.get(Resource, block.resource_id)
        if resource is None:
            continue
        if block.status == MaintenanceStatus.SCHEDULED:
            block.status = MaintenanceStatus.ACTIVE.value
            resource.status = (
                ResourceStatus.MAINTENANCE if block.end_at is not None else ResourceStatus.FAULTY
            )
            session.flush()
        if block.end_at is not None and block.end_at <= now:
            finish_block(repository, block, resource, block.end_at)
            session.flush()
    session.commit()
    return len(blocks)


def run_maintenance_transitions() -> None:
    """Rularea periodică din Scheduler, într-o sesiune nouă."""
    try:
        with get_session_factory()() as session:
            changed = apply_due_transitions(session, datetime.now(UTC))
        if changed:
            logger.info("Mentenanță: %s blocări au început sau s-au încheiat", changed)
    except Exception:
        logger.exception("Actualizarea stării mentenanțelor a eșuat")


def create_maintenance_scheduler() -> BackgroundScheduler:
    """Planificatorul cu job-ul mentenanței (nepornit)."""
    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        run_maintenance_transitions,
        "interval",
        seconds=MAINTENANCE_CHECK_SECONDS,
        id="maintenance-transitions",
        max_instances=1,
        coalesce=True,
    )
    return scheduler


@asynccontextmanager
async def maintenance_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Pornește job-ul mentenanței cât rulează aplicația și îl oprește la închidere."""
    scheduler = create_maintenance_scheduler()
    scheduler.start()
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)
