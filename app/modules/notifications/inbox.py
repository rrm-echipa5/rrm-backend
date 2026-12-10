import math

from app.core.errors import NotFoundError
from app.modules.notifications.repository import NotificationRepository
from app.modules.notifications.schemas import NotificationOut, NotificationPage
from app.modules.resources.schemas import PageMeta


class NotificationInbox:
    """Notificările in-app ale utilizatorului curent (KAN-113).

    Notificările pe e-mail și cele ale altor utilizatori nu se văd: pentru ele răspunsul este
    404, ca să nu se afle că există.

    Args:
        repository: Accesul la notificări.
        current_user_id: Id-ul utilizatorului care face cererea.
    """

    def __init__(self, repository: NotificationRepository, current_user_id: int) -> None:
        self._repository = repository
        self._current_user_id = current_user_id

    def list_notifications(self, *, unread_only: bool, page: int, size: int) -> NotificationPage:
        """O pagină de notificări, cele mai noi primele, cu numărul tuturor celor necitite."""
        items, total = self._repository.find_page(
            self._current_user_id, unread_only=unread_only, page=page, size=size
        )
        return NotificationPage(
            content=[NotificationOut.model_validate(item) for item in items],
            page=PageMeta(
                page=page, size=size, total_elements=total, total_pages=math.ceil(total / size)
            ),
            unread_count=self._repository.count_unread(self._current_user_id),
        )

    def mark_read(self, notification_id: int) -> NotificationOut:
        """Marchează notificarea ca citită; o notificare deja citită își păstrează ora."""
        notification = self._repository.find_own(self._current_user_id, notification_id)
        if notification is None:
            raise NotFoundError(f"Notificarea {notification_id} nu există.")
        if notification.read_at is None:
            self._repository.mark_read(notification)
        return NotificationOut.model_validate(notification)

    def mark_all_read(self) -> None:
        """Marchează ca citite toate notificările necitite ale utilizatorului."""
        self._repository.mark_all_read(self._current_user_id)
        self._repository.commit()
