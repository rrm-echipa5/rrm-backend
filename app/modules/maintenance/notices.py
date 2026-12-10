"""Notificările mentenanței: anularea rezervărilor, eliberarea intervalului și sesiunea întreruptă.

Toate trec prin Notification Service (KAN-112), în tranzacția blocării: dacă blocarea nu se
salvează, nu rămâne nicio notificare, iar e-mailurile pleacă după răspuns, cu reîncercare.
"""

import logging

from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.modules.maintenance.models import MaintenanceBlock
from app.modules.notifications.models import NotificationType
from app.modules.notifications.service import NotificationService
from app.modules.reservations.models import Reservation
from app.modules.reservations.repository import ReservationRepository
from app.modules.reservations.service import LOCAL_TIMEZONE, ReservationService
from app.modules.resources.models import Resource

logger = logging.getLogger(__name__)

# Câte sloturi alternative primește fiecare solicitant în notificare.
ALTERNATIVE_SLOTS_IN_NOTICE = 3


def describe_interval(reservation: Reservation) -> str:
    """Intervalul rezervării pentru mesaje: `20.11.2026, 10:00-12:00`."""
    start = reservation.start_at.astimezone(LOCAL_TIMEZONE)
    end = reservation.end_at.astimezone(LOCAL_TIMEZONE)
    return f"{start:%d.%m.%Y}, {start:%H:%M}-{end:%H:%M}"


class MaintenanceNotices:
    """Trimite notificările unei operații de mentenanță și le numără.

    Args:
        session: Sesiunea cererii (aceeași cu a blocării).
        notifications: Serviciul de notificări al cererii.
        email: Dacă se trimite și e-mail (`notifyByEmail`), pe lângă notificarea in-app.
    """

    def __init__(
        self, session: Session, notifications: NotificationService, *, email: bool
    ) -> None:
        self._session = session
        self._notifications = notifications
        self._email = email
        self.queued = 0

    def cancelled(
        self, reservation: Reservation, block: MaintenanceBlock, resource: Resource
    ) -> None:
        """Solicitantul (cu sloturi alternative) și coordonatorul echipei află de anulare."""
        interval = describe_interval(reservation)
        slots = self._alternative_slots(reservation)
        body = (
            f"Rezervarea ta pentru {resource.name} din {interval} a fost anulată din cauza "
            f"lucrărilor de mentenanță. Motiv: {block.reason}"
        )
        if slots:
            body += f" Intervale libere propuse: {slots}."
        self._send(
            reservation.requester_id,
            f"Rezervare anulată: {resource.name}",
            body,
            reservation,
            block,
        )
        coordinator_id = reservation.project.team.coordinator_id
        if coordinator_id != reservation.requester_id:
            self._send(
                coordinator_id,
                f"Rezervare anulată: {resource.name}",
                f"Rezervarea lui {reservation.requester.name} pentru {resource.name} din "
                f"{interval} (proiectul „{reservation.project.title}”) a fost anulată din cauza "
                f"lucrărilor de mentenanță. Motiv: {block.reason}",
                reservation,
                block,
            )

    def freed(self, reservation: Reservation, block: MaintenanceBlock, resource: Resource) -> None:
        """Mentenanța s-a scurtat sau s-a anulat: solicitantul poate rezerva din nou intervalul."""
        self._send(
            reservation.requester_id,
            f"Interval eliberat: {resource.name}",
            f"Intervalul {describe_interval(reservation)} pentru {resource.name} nu mai este "
            "blocat pentru mentenanță. Rezervarea anulată nu se reface automat, dar poți trimite "
            "o cerere nouă.",
            reservation,
            block,
            notification_type=NotificationType.MAINTENANCE_UPDATED,
        )

    def interrupted(
        self, reservation: Reservation, block: MaintenanceBlock, resource: Resource
    ) -> None:
        """Sesiunea în desfășurare a fost încheiată acum, pentru mentenanță."""
        self._send(
            reservation.requester_id,
            f"Sesiune întreruptă: {resource.name}",
            f"Sesiunea ta pe {resource.name} a fost încheiată acum, pentru lucrări de mentenanță. "
            f"Motiv: {block.reason}",
            reservation,
            block,
        )

    def _send(
        self,
        recipient_id: int,
        title: str,
        body: str,
        reservation: Reservation,
        block: MaintenanceBlock,
        notification_type: NotificationType = NotificationType.RESERVATION_CANCELLED_MAINTENANCE,
    ) -> None:
        self._notifications.notify(
            recipient_id,
            notification_type,
            title,
            body,
            reservation_id=reservation.id,
            maintenance_id=block.id,
            email=self._email,
        )
        self.queued += 1

    def _alternative_slots(self, reservation: Reservation) -> str:
        """Sloturile libere cele mai apropiate (KAN-74), după blocare, pentru solicitant.

        Se calculează după ce blocarea a ajuns în tranzacție, ca intervalul ei să fie ocupat.
        Dacă nu se pot calcula (de exemplu, solicitantul nu mai are rolul potrivit), notificarea
        pleacă fără ele: anularea contează mai mult decât propunerile.
        """
        service = ReservationService(
            ReservationRepository(self._session), reservation.requester_id
        )
        try:
            slots = service.list_alternative_slots(
                reservation.resource_id,
                reservation.start_at,
                reservation.end_at,
                limit=ALTERNATIVE_SLOTS_IN_NOTICE,
            )
        except ApiError:
            logger.warning("Fără sloturi alternative pentru rezervarea %s", reservation.id)
            return ""
        return "; ".join(
            f"{slot.resource.name}, {slot.start.astimezone(LOCAL_TIMEZONE):%d.%m.%Y %H:%M}-"
            f"{slot.end.astimezone(LOCAL_TIMEZONE):%H:%M}"
            for slot in slots
        )
