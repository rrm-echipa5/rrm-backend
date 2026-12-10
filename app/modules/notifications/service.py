from typing import Annotated

from fastapi import BackgroundTasks, Depends
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.notifications.models import Notification, NotificationChannel, NotificationType
from app.modules.notifications.outbox import deliver_after_commit


class NotificationService:
    """Serviciul comun prin care modulele trimit notificări (KAN-112).

    Notificările se salvează în tranzacția modulului care le trimite: dacă operația lui
    eșuează, nu rămâne nicio notificare. E-mailurile pleacă după răspuns, în fundal, doar
    pentru notificările care au ajuns în baza de date; cele eșuate le reia jobul de reîncercare,
    fără să afecteze operația care le-a produs.

    Args:
        session: Sesiunea cererii curente (aceeași cu a modulului care trimite).
        background_tasks: Sarcinile de după răspuns; fără ele, e-mailurile le trimite jobul.
    """

    def __init__(self, session: Session, background_tasks: BackgroundTasks | None = None) -> None:
        self._session = session
        self._background_tasks = background_tasks

    def notify(  # noqa: PLR0913 - câmpurile notificării din rrm-api.yaml
        self,
        recipient_id: int,
        notification_type: NotificationType,
        title: str,
        body: str,
        *,
        reservation_id: int | None = None,
        maintenance_id: int | None = None,
        email: bool = False,
    ) -> Notification:
        """Salvează notificarea în aplicație și, cu `email=True`, și e-mailul de trimis.

        Nu face commit și nici flush: notificarea intră în baza de date odată cu operația care
        a produs-o, iar erorile operației (de exemplu o constrângere încălcată) apar tot la
        commit-ul ei. Întoarce notificarea din aplicație.
        """
        in_app = self._new(
            NotificationChannel.IN_APP,
            recipient_id,
            notification_type,
            title,
            body,
            reservation_id,
            maintenance_id,
        )
        if email:
            message = self._new(
                NotificationChannel.EMAIL,
                recipient_id,
                notification_type,
                title,
                body,
                reservation_id,
                maintenance_id,
            )
            if self._background_tasks is not None:
                self._background_tasks.add_task(_deliver_saved, message)
        return in_app

    def _new(  # noqa: PLR0913
        self,
        channel: NotificationChannel,
        recipient_id: int,
        notification_type: NotificationType,
        title: str,
        body: str,
        reservation_id: int | None,
        maintenance_id: int | None,
    ) -> Notification:
        notification = Notification(
            recipient_id=recipient_id,
            channel=channel,
            type=notification_type,
            title=title,
            body=body,
            reservation_id=reservation_id,
            maintenance_id=maintenance_id,
        )
        self._session.add(notification)
        return notification


def _deliver_saved(message: Notification) -> None:
    """Trimite e-mailul după răspuns, dacă a ajuns în baza de date odată cu operația.

    Id-ul îl primește la commit-ul modulului care a trimis notificarea; dacă operația a fost
    anulată, e-mailul nu există și nu se trimite nimic.
    """
    identity = inspect(message).identity
    if identity is not None:
        deliver_after_commit([identity[0]])


def get_notification_service(
    session: Annotated[Session, Depends(get_session)], background_tasks: BackgroundTasks
) -> NotificationService:
    """Dependența FastAPI pentru serviciul de notificări al cererii curente."""
    return NotificationService(session, background_tasks)
