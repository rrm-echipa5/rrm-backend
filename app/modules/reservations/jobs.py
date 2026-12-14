import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.modules.notifications.models import NotificationType
from app.modules.notifications.service import NotificationService
from app.modules.reservations.models import Reservation, ReservationStatus
from app.modules.reservations.repository import ReservationRepository
from app.modules.reservations.service import LOCAL_TIMEZONE
from app.modules.settings.store import SettingsStore

logger = logging.getLogger(__name__)

AUTO_CANCEL_REASON = "Fără check-in în termen."
EXPIRED_REQUEST_REASON = "Cererea nu a fost aprobată până la începutul intervalului."
REMINDER_SETTING = "reminders.hoursBefore"


def close_overdue_reservations(session: Session, now: datetime) -> None:
    """Închide rezervările rămase în urmă (KAN-79).

    Rezervările confirmate fără check-in până la termen devin `AUTO_CANCELLED`: intervalul și
    orele din bugetul proiectului se eliberează, iar solicitantul primește o notificare. La fel
    cererile rămase în așteptare până la începutul intervalului (KAN-243): nu mai pot fi
    folosite, deci nu mai ocupă resursa și nici lista aprobatorilor. Cele în desfășurare al
    căror interval s-a terminat devin `COMPLETED`, cu check-out la sfârșitul intervalului.
    E-mailurile le trimite jobul de reîncercare, la următoarea rulare.
    """
    repository = ReservationRepository(session)
    notifications = NotificationService(session)
    for reservation in repository.lock_expired_pending(now):
        reservation.status = ReservationStatus.AUTO_CANCELLED
        reservation.cancelled_at = now
        reservation.cancel_reason = EXPIRED_REQUEST_REASON
        notifications.notify(
            reservation.requester_id,
            NotificationType.RESERVATION_AUTO_CANCELLED,
            f"Cerere expirată: {reservation.resource.name}",
            _expired_request_body(reservation),
            reservation_id=reservation.id,
            email=True,
        )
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


def _expired_request_body(reservation: Reservation) -> str:
    start = reservation.start_at.astimezone(LOCAL_TIMEZONE)
    end = reservation.end_at.astimezone(LOCAL_TIMEZONE)
    return (
        f"Cererea pentru {reservation.resource.name} din {start:%d.%m.%Y}, "
        f"{start:%H:%M}-{end:%H:%M} a expirat: nu a fost aprobată până la începutul "
        "intervalului. Trimite o cerere nouă pentru un interval din viitor."
    )


def send_due_reminders(session: Session, now: datetime) -> None:
    """Trimite reminderele de dinaintea rezervărilor confirmate (KAN-114).

    Momentele de reminder sunt începutul rezervării minus fiecare valoare din
    `reminders.hoursBefore`. Contează doar cele trecute până la `now` și de după confirmare: o
    rezervare confirmată cu o oră înainte nu primește reminderul de 24 de ore. Un reminder
    pleacă o singură dată: dacă rezervarea are deja unul de după cel mai recent moment, nu se
    trimite altul, iar după o oprire a jobului pleacă unul singur, pentru momentul cel mai
    recent. E-mailurile le trimite jobul de reîncercare, la următoarea rulare.
    """
    hours = SettingsStore(session).positive_int_list(REMINDER_SETTING)
    repository = ReservationRepository(session)
    upcoming = repository.lock_confirmed_starting(now, now + timedelta(hours=max(hours)))
    last_sent = repository.last_reminders([reservation.id for reservation in upcoming])
    notifications = NotificationService(session)
    for reservation in upcoming:
        confirmed_at = max(
            [reservation.created_at, *(approval.decided_at for approval in reservation.approvals)]
        )
        moments = [reservation.start_at - timedelta(hours=hour) for hour in hours]
        due = [moment for moment in moments if confirmed_at < moment <= now]
        if not due:
            continue
        sent_at = last_sent.get(reservation.id)
        if sent_at is not None and sent_at >= max(due):
            continue
        reminder = notifications.notify(
            reservation.requester_id,
            NotificationType.RESERVATION_REMINDER,
            f"Reminder: {reservation.resource.name}",
            _reminder_body(reservation),
            reservation_id=reservation.id,
            email=True,
        )
        reminder.created_at = now
    session.commit()


def _reminder_body(reservation: Reservation) -> str:
    start = reservation.start_at.astimezone(LOCAL_TIMEZONE)
    end = reservation.end_at.astimezone(LOCAL_TIMEZONE)
    deadline = reservation.check_in_deadline.astimezone(LOCAL_TIMEZONE)
    return (
        f"Rezervarea ta pentru {reservation.resource.name} începe pe {start:%d.%m.%Y}, "
        f"{start:%H:%M}-{end:%H:%M}. Check-in-ul se face până la {deadline:%H:%M}."
    )


JOBS = (
    (close_overdue_reservations, "Închiderea rezervărilor rămase în urmă a eșuat"),
    (send_due_reminders, "Trimiterea reminderelor a eșuat"),
)


def run_reservation_jobs() -> None:
    """Jobul periodic: închide rezervările rămase în urmă și trimite reminderele.

    Fiecare pas rulează în sesiunea lui, ca o eroare într-unul să nu-l oprească pe celălalt.
    """
    for job, failure in JOBS:
        try:
            with get_session_factory()() as session:
                job(session, datetime.now(UTC))
        except Exception:
            logger.exception(failure)
