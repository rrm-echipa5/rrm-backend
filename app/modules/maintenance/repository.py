from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from app.modules.maintenance.models import MaintenanceBlock
from app.modules.reservations.models import Reservation
from app.modules.resources.models import Resource
from app.modules.users.models import User

# Blocările care țin resursa ocupată și nu se pot suprapune (`maintenance_no_overlap`).
OPEN_STATUSES = ("SCHEDULED", "ACTIVE")

# Rezervările și cererile pe care o blocare le anulează; `IN_PROGRESS` se tratează separat.
CANCELLABLE_STATUSES = ("PENDING", "PENDING_ADMIN", "CONFIRMED")

SORTABLE_COLUMNS = {
    "start": MaintenanceBlock.start_at,
    "createdAt": MaintenanceBlock.created_at,
}


@dataclass(frozen=True)
class MaintenanceFilter:
    """Filtrele istoricului de mentenanță al unei resurse."""

    resource_id: int
    statuses: tuple[str, ...] = ()
    start: datetime | None = None
    end: datetime | None = None
    sort_field: str = "start"
    descending: bool = True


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

    def cancelled_counts(self, maintenance_ids: Sequence[int]) -> dict[int, int]:
        """Numărul de rezervări anulate de fiecare blocare."""
        if not maintenance_ids:
            return {}
        rows = self._session.execute(
            select(Reservation.maintenance_id, func.count())
            .where(Reservation.maintenance_id.in_(maintenance_ids))
            .group_by(Reservation.maintenance_id)
        ).all()
        return {maintenance_id: count for maintenance_id, count in rows if maintenance_id}

    def has_other_active_block(self, resource_id: int, maintenance_id: int) -> bool:
        """Dacă resursa mai are o blocare în curs, în afară de cea dată."""
        statement = select(MaintenanceBlock.id).where(
            MaintenanceBlock.resource_id == resource_id,
            MaintenanceBlock.status == "ACTIVE",
            MaintenanceBlock.id != maintenance_id,
        )
        return self._session.scalar(statement.limit(1)) is not None

    def find_page(
        self, maintenance_filter: MaintenanceFilter, page: int, size: int
    ) -> tuple[Sequence[MaintenanceBlock], int]:
        """O pagină din istoricul de mentenanță al resursei și numărul total."""
        statement = self._filtered(maintenance_filter)
        total = self._session.scalar(select(func.count()).select_from(statement.subquery()))
        column = SORTABLE_COLUMNS[maintenance_filter.sort_field]
        order = column.desc() if maintenance_filter.descending else column.asc()
        items = self._session.scalars(
            statement.order_by(order, MaintenanceBlock.id.desc()).offset(page * size).limit(size)
        ).all()
        return items, total or 0

    def find_due_transitions(self, now: datetime) -> Sequence[MaintenanceBlock]:
        """Blocările care trebuie să înceapă sau să se încheie acum (pentru Scheduler)."""
        statement = (
            select(MaintenanceBlock)
            .where(
                or_(
                    (MaintenanceBlock.status == "SCHEDULED") & (MaintenanceBlock.start_at <= now),
                    (MaintenanceBlock.status == "ACTIVE")
                    & MaintenanceBlock.end_at.is_not(None)
                    & (MaintenanceBlock.end_at <= now),
                )
            )
            .order_by(MaintenanceBlock.start_at)
            .with_for_update(skip_locked=True)
        )
        return self._session.scalars(statement).all()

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

    @staticmethod
    def _filtered(maintenance_filter: MaintenanceFilter) -> Select[MaintenanceBlock]:
        statement = select(MaintenanceBlock).where(
            MaintenanceBlock.resource_id == maintenance_filter.resource_id
        )
        if maintenance_filter.statuses:
            statement = statement.where(MaintenanceBlock.status.in_(maintenance_filter.statuses))
        if maintenance_filter.start is not None:
            statement = statement.where(
                or_(
                    MaintenanceBlock.end_at.is_(None),
                    MaintenanceBlock.end_at > maintenance_filter.start,
                )
            )
        if maintenance_filter.end is not None:
            statement = statement.where(MaintenanceBlock.start_at < maintenance_filter.end)
        return statement
