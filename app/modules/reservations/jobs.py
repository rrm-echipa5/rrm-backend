import logging
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.modules.notifications.models import NotificationType
from app.modules.notifications.service import NotificationService
from app.modules.reservations.models import Reservation, ReservationStatus
from app.modules.reservations.repository import ReservationRepository
from app.modules.reservations.service import LOCAL_TIMEZONE

logger = logging.getLogger(__name__)

AUTO_CANCEL_REASON = "Fără check-in în termen."


def close_overdue_reservations(session: Session, now: datetime) -> None:
    """Închide rezervările rămase în urmă (KAN-79).

    Rezervările confirmate fără check-in până la termen devin `AUTO_CANCELLED`: intervalul și
    orele din bugetul proiectului se eliberează, iar solicitantul primește o notificare. Cele
    în desfășurare al căror interval s-a terminat devin `COMPLETED`, cu check-out la sfârșitul
    intervalului. E-mailurile le trimite jobul de reîncercare, la următoarea rulare.
    """
    repository = ReservationRepository(session)
    notifications = NotificationService(session)
    for reservation in repository.lock_missed_check_ins(now):
        reservation.status = ReservationStatus.AUTO_CANCELLED
        reservation.cancelled_at = now
        reservation.cancel_reason = AUTO_CANCEL_REASON
        notifications.notify(
            reservation.requester_id,
            NotificationType.RESERVATION_AUTO_CANCELLED,
            f"Rezervare anulată automat: {reservation.resource.name}",
            _auto_cancel_body(reservation),
            reservation_id=reservation.id,
            email=True,
        )
    for reservation in repository.lock_ended_in_progress(now):
        reservation.status = ReservationStatus.COMPLETED
        reservation.check_out_at = reservation.end_at
    session.commit()


def _auto_cancel_body(reservation: Reservation) -> str:
    start = reservation.start_at.astimezone(LOCAL_TIMEZONE)
    end = reservation.end_at.astimezone(LOCAL_TIMEZONE)
    deadline = reservation.check_in_deadline.astimezone(LOCAL_TIMEZONE)
    return (
        f"Rezervarea pentru {reservation.resource.name} din {start:%d.%m.%Y}, "
        f"{start:%H:%M}-{end:%H:%M} a fost anulată automat: check-in-ul nu s-a făcut până la "
        f"{deadline:%H:%M}."
    )


def run_reservation_jobs() -> None:
    """Jobul periodic: închide rezervările rămase în urmă, într-o sesiune proprie."""
    try:
        with get_session_factory()() as session:
            close_overdue_reservations(session, datetime.now(UTC))
    except Exception:
        logger.exception("Închiderea rezervărilor rămase în urmă a eșuat")
