from collections.abc import Sequence

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.orm import Session

from app.modules.notifications.models import Notification, NotificationChannel


def _inbox(recipient_id: int) -> list[ColumnElement[bool]]:
    """Notificările din aplicație ale unui utilizator (indexul `notifications_inbox_idx`)."""
    return [
        Notification.recipient_id == recipient_id,
        Notification.channel == NotificationChannel.IN_APP,
    ]


class NotificationRepository:
    """Citește și marchează notificările in-app ale unui utilizator.

    Args:
        session: Sesiunea SQLAlchemy a cererii curente.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def find_page(
        self, recipient_id: int, *, unread_only: bool, page: int, size: int
    ) -> tuple[Sequence[Notification], int]:
        """O pagină de notificări, cele mai noi primele, și numărul celor filtrate."""
        conditions = _inbox(recipient_id)
        if unread_only:
            conditions.append(Notification.read_at.is_(None))
        total = self._session.scalar(select(func.count()).where(*conditions)) or 0
        items = self._session.scalars(
            select(Notification)
            .where(*conditions)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .offset(page * size)
            .limit(size)
        ).all()
        return items, total

    def count_unread(self, recipient_id: int) -> int:
        """Numărul notificărilor necitite ale utilizatorului."""
        statement = select(func.count()).where(
            *_inbox(recipient_id), Notification.read_at.is_(None)
        )
        return self._session.scalar(statement) or 0

    def find_own(self, recipient_id: int, notification_id: int) -> Notification | None:
        """Notificarea in-app a utilizatorului, blocată până la commit, sau `None`."""
        statement = (
            select(Notification)
            .where(Notification.id == notification_id, *_inbox(recipient_id))
            .with_for_update()
        )
        return self._session.scalars(statement).first()

    def mark_all_read(self, recipient_id: int) -> None:
        """Completează `read_at` la toate notificările necitite ale utilizatorului."""
        self._session.execute(
            update(Notification)
            .where(*_inbox(recipient_id), Notification.read_at.is_(None))
            .values(read_at=func.now())
        )

    def mark_read(self, notification: Notification) -> None:
        """Completează `read_at` cu ora bazei de date (ca la `mark_all_read`) și salvează."""
        notification.read_at = func.now()
        self._session.commit()
        self._session.refresh(notification)

    def commit(self) -> None:
        """Salvează modificările."""
        self._session.commit()
