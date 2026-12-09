from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.notifications.models import Notification

IN_APP = "IN_APP"


class NotificationRepository:
    """Citește notificările unui utilizator.

    Doar notificările `IN_APP` au stare citit/necitit; cele `EMAIL` au mereu `read_at` gol.

    Args:
        session: Sesiunea SQLAlchemy a cererii curente.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def count_unread(self, recipient_id: int) -> int:
        """Numărul notificărilor in-app necitite ale utilizatorului."""
        statement = select(func.count(Notification.id)).where(
            Notification.recipient_id == recipient_id,
            Notification.channel == IN_APP,
            Notification.read_at.is_(None),
        )
        return self._session.scalar(statement) or 0
