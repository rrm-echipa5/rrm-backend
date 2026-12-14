from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import (
    Exists,
    RowMapping,
    Select,
    exists,
    func,
    literal,
    or_,
    select,
    text,
)
from sqlalchemy.orm import Session

from app.modules.maintenance.models import MaintenanceBlock
from app.modules.reservations.models import Reservation
from app.modules.reservations.repository import BLOCKING_RESERVATION_STATUSES
from app.modules.resources.models import Resource, ResourceCategory, ResourceFile
from app.modules.users.models import User


def _contains_pattern(query: str) -> str:
    r"""Modelul `ILIKE` pentru „conține textul”, cu `\`, `%` și `_` luate literal (KAN-234)."""
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


# Câmpurile după care se poate sorta catalogul (`sort=câmp,asc|desc`).
SORTABLE_COLUMNS = {
    "id": Resource.id,
    "name": Resource.name,
    "location": Resource.location,
    "status": Resource.status,
    "createdAt": Resource.created_at,
}

# Rezervările care blochează scoaterea resursei din catalog (409 RESOURCE_HAS_RESERVATIONS).
ACTIVE_RESERVATIONS_QUERY = text(
    """
    SELECT EXISTS (
        SELECT 1 FROM reservations
        WHERE resource_id = :resource_id
          AND status IN ('PENDING', 'PENDING_ADMIN', 'CONFIRMED', 'IN_PROGRESS')
          AND end_at > now()
    )
    """
)

# Resursele dintre cele date pentru care utilizatorul are o certificare valabilă (`ACTIVE`):
# nerevocată și neexpirată, după vederea `certification_statuses`.
CERTIFIED_RESOURCES_QUERY = text(
    """
    SELECT resource_id FROM certification_statuses
    WHERE user_id = :user_id
      AND resource_id = ANY(:resource_ids)
      AND status = 'ACTIVE'
    """
)

# Certificările unui utilizator, cu starea din vederea `certification_statuses`, doar pentru
# resursele din catalog. Pe fiecare resursă, certificarea nerevocată vine prima, ca fișa
# resursei din frontend să o găsească înaintea celor revocate. Ordinea e suficientă doar
# pentru că indexul unic `certifications_one_open_uq` permite cel mult o certificare
# nerevocată pe resursă; fără el, una `EXPIRED` mai nouă ar putea ieși înaintea uneia `ACTIVE`.
USER_CERTIFICATIONS_QUERY = text(
    """
    SELECT c.id, c.level, c.status, c.granted_at, c.expires_at, c.revoked_at, c.revoke_reason,
           u.id AS user_id, u.name AS user_name, u.email AS user_email,
           r.id AS resource_id, r.name AS resource_name,
           g.id AS granted_by_id, g.name AS granted_by_name, g.email AS granted_by_email
    FROM certification_statuses c
    JOIN users u ON u.id = c.user_id
    JOIN resources r ON r.id = c.resource_id
    JOIN users g ON g.id = c.granted_by
    WHERE c.user_id = :user_id AND r.deleted_at IS NULL
    ORDER BY r.name, r.id, c.revoked_at IS NOT NULL, c.granted_at DESC, c.id
    """
)


@dataclass(frozen=True)
class ResourceFilter:
    """Filtrele și sortarea catalogului de resurse.

    `tags` păstrează doar resursele care au toate tag-urile cerute, iar `administrator_id`
    doar resursele administrate de utilizatorul dat (filtrul `administeredByMe`).
    `free_between` păstrează doar resursele libere în intervalul `[start, end)`.
    """

    category_id: int | None = None
    statuses: tuple[str, ...] = ()
    query: str | None = None
    tags: tuple[str, ...] = ()
    administrator_id: int | None = None
    free_between: tuple[datetime, datetime] | None = None
    sort_field: str = "name"
    descending: bool = False


class ResourceRepository:
    """Citește și scrie resursele și categoriile în PostgreSQL.

    Args:
        session: Sesiunea SQLAlchemy a cererii curente.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def list_categories(self) -> Sequence[ResourceCategory]:
        """Întoarce toate categoriile, în ordinea id-ului."""
        return self._session.scalars(select(ResourceCategory).order_by(ResourceCategory.id)).all()

    def category_exists(self, category_id: int) -> bool:
        """Verifică dacă există categoria cu id-ul dat."""
        return self._session.get(ResourceCategory, category_id) is not None

    def user_exists(self, user_id: int) -> bool:
        """Verifică dacă există utilizatorul cu id-ul dat."""
        return self.find_user(user_id) is not None

    def find_user(self, user_id: int) -> User | None:
        """Întoarce utilizatorul cu id-ul dat sau `None`."""
        return self._session.get(User, user_id)

    def find_page(
        self, resource_filter: ResourceFilter, page: int, size: int
    ) -> tuple[Sequence[Resource], int]:
        """Întoarce o pagină din catalog și numărul total de resurse care trec de filtre."""
        statement = self._filtered(resource_filter)
        total = self._session.scalar(select(func.count()).select_from(statement.subquery())) or 0
        column = SORTABLE_COLUMNS[resource_filter.sort_field]
        order = column.desc() if resource_filter.descending else column.asc()
        items = self._session.scalars(
            statement.order_by(order, Resource.id).offset(page * size).limit(size)
        ).all()
        return items, total

    def find_by_id(self, resource_id: int) -> Resource | None:
        """Întoarce resursa nestearsă cu id-ul dat sau `None`."""
        statement = select(Resource).where(
            Resource.id == resource_id, Resource.deleted_at.is_(None)
        )
        return self._session.scalars(statement).first()

    def certified_resource_ids(self, user_id: int, resource_ids: Sequence[int]) -> set[int]:
        """Întoarce id-urile resurselor pentru care utilizatorul are o certificare valabilă."""
        if not resource_ids:
            return set()
        rows = self._session.scalars(
            CERTIFIED_RESOURCES_QUERY,
            {"user_id": user_id, "resource_ids": list(resource_ids)},
        )
        return set(rows)

    def list_user_certifications(self, user_id: int) -> Sequence[RowMapping]:
        """Întoarce certificările utilizatorului, cu starea lor, ordonate după resursă."""
        return (
            self._session.execute(USER_CERTIFICATIONS_QUERY, {"user_id": user_id}).mappings().all()
        )

    def has_active_reservations(self, resource_id: int) -> bool:
        """Verifică dacă resursa are cereri în așteptare sau rezervări care nu s-au încheiat."""
        result = self._session.scalar(ACTIVE_RESERVATIONS_QUERY, {"resource_id": resource_id})
        return bool(result)

    def list_files(self, resource_id: int) -> Sequence[ResourceFile]:
        """Întoarce fișierele resursei, în ordinea încărcării."""
        statement = (
            select(ResourceFile)
            .where(ResourceFile.resource_id == resource_id)
            .order_by(ResourceFile.uploaded_at, ResourceFile.id)
        )
        return self._session.scalars(statement).all()

    def find_file(self, resource_id: int, file_id: int) -> ResourceFile | None:
        """Întoarce fișierul cu id-ul dat, doar dacă aparține resursei date."""
        statement = select(ResourceFile).where(
            ResourceFile.id == file_id, ResourceFile.resource_id == resource_id
        )
        return self._session.scalars(statement).first()

    def add_file(self, file: ResourceFile) -> None:
        """Salvează metadatele unui fișier nou și le reîncarcă (id, data încărcării)."""
        self._session.add(file)
        self._session.commit()
        self._session.refresh(file)

    def delete_file(self, file: ResourceFile) -> None:
        """Șterge metadatele fișierului."""
        self._session.delete(file)
        self._session.commit()

    def add(self, resource: Resource) -> None:
        """Adaugă o resursă nouă și obține id-ul ei din baza de date."""
        self._session.add(resource)
        self._session.flush()

    def commit_and_refresh(self, resource: Resource) -> None:
        """Salvează modificările și reîncarcă resursa, cu categoria și administratorul."""
        self._session.commit()
        self._session.refresh(resource)

    @staticmethod
    def _filtered(resource_filter: ResourceFilter) -> Select[Resource]:
        statement = select(Resource).where(Resource.deleted_at.is_(None))
        if resource_filter.category_id is not None:
            statement = statement.where(Resource.category_id == resource_filter.category_id)
        if resource_filter.statuses:
            statement = statement.where(Resource.status.in_(resource_filter.statuses))
        if resource_filter.query:
            pattern = _contains_pattern(resource_filter.query)
            # Specificațiile se caută în chei și valori, nu în textul JSON întreg: altfel `"`,
            # `:` sau `{` ar găsi orice resursă (KAN-234).
            specification = (
                func.jsonb_each_text(Resource.specifications)
                .table_valued("key", "value")
                .render_derived()
            )
            in_specifications = exists(
                select(literal(1))
                .select_from(specification)
                .where(
                    or_(
                        specification.c.key.ilike(pattern, escape="\\"),
                        specification.c.value.ilike(pattern, escape="\\"),
                    )
                )
            )
            statement = statement.where(
                or_(
                    Resource.name.ilike(pattern, escape="\\"),
                    Resource.location.ilike(pattern, escape="\\"),
                    in_specifications,
                )
            )
        if resource_filter.tags:
            statement = statement.where(Resource.tags.contains(list(resource_filter.tags)))
        if resource_filter.administrator_id is not None:
            statement = statement.where(
                Resource.administrator_id == resource_filter.administrator_id
            )
        if resource_filter.free_between is not None:
            start, end = resource_filter.free_between
            statement = statement.where(
                ~_reservation_overlaps(start, end), ~_maintenance_overlaps(start, end)
            )
        return statement


def _reservation_overlaps(start: datetime, end: datetime) -> Exists:
    """O rezervare care ocupă resursa atinge intervalul `[start, end)`.

    Aceleași stări ca la crearea cererii (`POST /reservations`): în așteptare, confirmată sau
    în curs.
    """
    return exists().where(
        Reservation.resource_id == Resource.id,
        Reservation.status.in_(BLOCKING_RESERVATION_STATUSES),
        Reservation.start_at < end,
        Reservation.end_at > start,
    )


def _maintenance_overlaps(start: datetime, end: datetime) -> Exists:
    """O mentenanță neanulată a resursei atinge intervalul `[start, end)`.

    Aceeași regulă ca la crearea cererii: una încheiată ține până la `ended_at`, iar una fără
    sfârșit, la nesfârșit.
    """
    maintenance_end = func.coalesce(
        MaintenanceBlock.ended_at,
        MaintenanceBlock.end_at,
        literal("infinity").cast(MaintenanceBlock.end_at.type),
    )
    return exists().where(
        MaintenanceBlock.resource_id == Resource.id,
        MaintenanceBlock.status != "CANCELLED",
        MaintenanceBlock.start_at < end,
        maintenance_end > start,
    )
