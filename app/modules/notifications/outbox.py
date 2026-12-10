import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.modules.notifications.email import EmailSender, get_email_sender
from app.modules.notifications.models import Notification, NotificationChannel
from app.modules.settings.models import AppSetting
from app.modules.users.models import User

logger = logging.getLogger(__name__)

EMAIL_RETRY_SETTING = "notifications.emailRetryMinutes"
# Pauzele dintre încercări când lipsește setarea globală (rrm-api.yaml).
DEFAULT_RETRY_MINUTES = (5, 15, 60)
# Lungimea coloanei `notifications.last_error`.
MAX_ERROR_LENGTH = 500


def retry_minutes(session: Session) -> tuple[int, ...]:
    """Pauzele dintre încercări, din setarea `notifications.emailRetryMinutes`."""
    value = session.scalar(select(AppSetting.value).where(AppSetting.key == EMAIL_RETRY_SETTING))
    if isinstance(value, list) and value and all(type(m) is int and m > 0 for m in value):
        return tuple(value)
    return DEFAULT_RETRY_MINUTES


def next_attempt_at(notification: Notification, pauses: Sequence[int]) -> datetime | None:
    """Momentul următoarei încercări sau `None` dacă încercările s-au terminat.

    Prima încercare se face imediat; încercarea `k + 1` vine după suma primelor `k` pauze,
    numărate de la crearea notificării.
    """
    attempts = notification.send_attempts
    if attempts > len(pauses):
        return None
    return notification.created_at + timedelta(minutes=sum(pauses[:attempts]))


def deliver_emails(
    session: Session,
    sender: EmailSender,
    *,
    notification_ids: Sequence[int] | None = None,
    now: datetime | None = None,
) -> int:
    """Trimite e-mailurile netrimise și întoarce câte au plecat.

    Cu `notification_ids` (trimiterea de după commit) încearcă doar acele e-mailuri, dacă nu
    și-au terminat încercările; fără ele (jobul de reîncercare) le ia pe cele a căror pauză a
    trecut. Rândurile sunt blocate cât se trimit, ca jobul și trimiterea de după commit să nu
    trimită același e-mail de două ori, iar rezultatul fiecărui e-mail se salvează imediat după
    trimitere. O eroare SMTP crește `send_attempts` și se păstrează în `last_error`; nu se
    propagă.
    """
    now = now or datetime.now(UTC)
    pauses = retry_minutes(session)
    pending = (
        Notification.channel == NotificationChannel.EMAIL,
        Notification.sent_at.is_(None),
        Notification.send_attempts <= len(pauses),
    )
    candidates = select(Notification.id).where(*pending).order_by(Notification.created_at)
    if notification_ids is not None:
        if not notification_ids:
            return 0
        candidates = candidates.where(Notification.id.in_(notification_ids))
    sent = 0
    for notification_id in session.scalars(candidates).all():
        row = session.execute(
            select(Notification, User.email)
            .join(User, User.id == Notification.recipient_id)
            .where(Notification.id == notification_id, *pending)
            .with_for_update(of=Notification, skip_locked=True)
        ).first()
        if row is None:
            session.rollback()
            continue
        notification, address = row
        due = next_attempt_at(notification, pauses)
        if due is None or (notification_ids is None and due > now):
            session.rollback()
            continue
        notification.send_attempts += 1
        try:
            sender.send(address, notification.title, notification.body)
        except Exception as error:
            notification.last_error = f"{type(error).__name__}: {error}"[:MAX_ERROR_LENGTH]
            logger.warning("E-mailul %s nu a fost trimis: %s", notification.id, error)
        else:
            notification.sent_at = now
            notification.last_error = None
            sent += 1
        session.commit()
    return sent


def deliver_after_commit(notification_ids: list[int]) -> None:
    """Trimite e-mailurile unei cereri după răspuns (BackgroundTasks), într-o sesiune nouă."""
    sender = get_email_sender()
    if sender is None:
        return
    try:
        with get_session_factory()() as session:
            deliver_emails(session, sender, notification_ids=notification_ids)
    except Exception:
        logger.exception("Trimiterea e-mailurilor %s a eșuat", notification_ids)


def retry_pending_emails() -> None:
    """Jobul periodic: reîncearcă e-mailurile netrimise a căror pauză a trecut."""
    sender = get_email_sender()
    if sender is None:
        return
    try:
        with get_session_factory()() as session:
            deliver_emails(session, sender)
    except Exception:
        logger.exception("Reîncercarea e-mailurilor netrimise a eșuat")
