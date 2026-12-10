from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.modules.maintenance.models import MaintenanceBlock
from app.modules.reservations.models import Reservation
from app.modules.resources.models import Resource
from app.modules.users.models import User

# Blocările care țin resursa ocupată și nu se pot suprapune (`maintenance_no_overlap`).
OPEN_STATUSES = ("SCHEDULED", "ACTIVE")

# Rezervările și cererile pe care o blocare le anulează; `IN_PROGRESS` se tratează separat.
CANCELLABLE_STATUSES = ("PENDING", "PENDING_ADMIN", "CONFIRMED")


class MaintenanceRepository:
    """Citește și scrie blocările de mentenanță și rezervările afectate de ele.

    Args:
        session: Sesiunea SQLAlchemy a cererii curente.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    @property
    def session(self) -> Session:
        """Sesiunea cererii, pentru serviciile din aceeași tranzacție (rezervări, notificări)."""
        return self._session

    def find_resource(self, resource_id: int, *, for_update: bool = False) -> Resource | None:
        """Resursa nestearsă; cu `for_update`, blocată până la commit.

        Astfel, două blocări simultane pe aceeași resursă se verifică pe rând.
        """
        statement = select(Resource).where(
            Resource.id == resource_id, Resource.deleted_at.is_(None)
        )
        if for_update:
            statement = statement.with_for_update(of=Resource)
        return self._session.scalars(statement).first()

    def find_user(self, user_id: int) -> User | None:
        """Utilizatorul cu id-ul dat sau `None`."""
        return self._session.get(User, user_id)

    def find_block(self, resource_id: int, maintenance_id: int) -> MaintenanceBlock | None:
        """Blocarea, doar dacă e a resursei date."""
        statement = select(MaintenanceBlock).where(
            MaintenanceBlock.id == maintenance_id, MaintenanceBlock.resource_id == resource_id
        )
        return self._session.scalars(statement).first()

    def find_overlapping_block(
        self,
        resource_id: int,
        start: datetime,
        end: datetime | None,
        exclude_id: int | None = None,
    ) -> MaintenanceBlock | None:
        """O blocare programată sau în curs care se suprapune cu `[start, end)`."""
        statement = select(MaintenanceBlock).where(
            MaintenanceBlock.resource_id == resource_id,
            MaintenanceBlock.status.in_(OPEN_STATUSES),
            or_(MaintenanceBlock.end_at.is_(None), MaintenanceBlock.end_at > start),
        )
        if end is not None:
            statement = statement.where(MaintenanceBlock.start_at < end)
        if exclude_id is not None:
            statement = statement.where(MaintenanceBlock.id != exclude_id)
        return self._session.scalars(statement.order_by(MaintenanceBlock.start_at)).first()

    def find_active_reservations(
        self, resource_id: int, start: datetime, end: datetime | None, statuses: Sequence[str]
    ) -> Sequence[Reservation]:
        """Rezervările cu stările date care se suprapun cu `[start, end)`, în ordinea începutului.

        Fără `end` (durată nedeterminată), toate cele care se termină după `start`.
        """
        statement = select(Reservation).where(
            Reservation.resource_id == resource_id,
            Reservation.status.in_(statuses),
            Reservation.end_at > start,
        )
        if end is not None:
            statement = statement.where(Reservation.start_at < end)
        return self._session.scalars(statement.order_by(Reservation.start_at)).unique().all()

    def find_cancelled_by(self, maintenance_id: int) -> Sequence[Reservation]:
        """Rezervările și cererile anulate de blocarea dată."""
        statement = (
            select(Reservation)
            .where(Reservation.maintenance_id == maintenance_id)
            .order_by(Reservation.start_at)
        )
        return self._session.scalars(statement).unique().all()

    def add(self, block: MaintenanceBlock) -> None:
        """Adaugă blocarea și obține id-ul ei, înainte de anularea rezervărilor."""
        self._session.add(block)
        self._session.flush()

    def flush(self) -> None:
        """Trimite modificările în tranzacție, ca verificările următoare să le vadă."""
        self._session.flush()

    def commit(self) -> None:
        """Salvează blocarea, rezervările anulate și notificările, într-o singură tranzacție."""
        self._session.commit()
