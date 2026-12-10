from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response, status
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.auth.dependencies import CurrentUser
from app.modules.notifications.inbox import NotificationInbox
from app.modules.notifications.repository import NotificationRepository
from app.modules.notifications.schemas import NotificationOut, NotificationPage
from app.modules.resources.router import PROBLEM_RESPONSES

router = APIRouter(prefix="/users/me/notifications", tags=["Notificări"])

NotificationId = Annotated[int, Path(ge=1, description="Identificatorul notificării.")]


def get_inbox(
    session: Annotated[Session, Depends(get_session)], user: CurrentUser
) -> NotificationInbox:
    """Notificările utilizatorului autentificat (fără token valid: 401)."""
    return NotificationInbox(NotificationRepository(session), user.id)


Inbox = Annotated[NotificationInbox, Depends(get_inbox)]


@router.get("", responses=PROBLEM_RESPONSES)
def list_my_notifications(
    inbox: Inbox,
    unread_only: Annotated[bool, Query(alias="unreadOnly")] = False,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> NotificationPage:
    """Notificările in-app ale utilizatorului curent, cele mai noi primele.

    `unreadCount` numără toate notificările necitite, pentru insigna din meniu.
    Roluri: orice utilizator autentificat.
    """
    return inbox.list_notifications(unread_only=unread_only, page=page, size=size)


@router.post("/read-all", status_code=status.HTTP_204_NO_CONTENT, responses=PROBLEM_RESPONSES)
def mark_all_notifications_read(inbox: Inbox) -> Response:
    """Marchează ca citite toate notificările. Roluri: orice utilizator autentificat."""
    inbox.mark_all_read()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{notification_id}/read", responses=PROBLEM_RESPONSES)
def mark_notification_read(notification_id: NotificationId, inbox: Inbox) -> NotificationOut:
    """Marchează notificarea ca citită; repetată, păstrează ora primei citiri.

    Notificarea altui utilizator dă 404. Roluri: orice utilizator autentificat.
    """
    return inbox.mark_read(notification_id)
