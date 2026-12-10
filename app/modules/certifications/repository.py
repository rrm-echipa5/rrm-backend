from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Integer,
    RowMapping,
    Select,
    String,
    Text,
    column,
    func,
    or_,
    select,
    table,
)
from sqlalchemy.orm import Session, aliased

from app.modules.certifications.models import Certification
from app.modules.resources.models import Resource
from app.modules.users.models import User

# Vederea `certification_statuses` din `db/schema.sql`: certificările, cu starea calculată.
CERTIFICATION_STATUSES = table(
    "certification_statuses",
    column("id", BigInteger),
    column("user_id", BigInteger),
    column("resource_id", BigInteger),
    column("level", Integer),
    column("granted_at", DateTime(timezone=True)),
    column("granted_by", BigInteger),
    column("expires_at", Date),
    column("revoked_at", DateTime(timezone=True)),
    column("revoke_reason", String),
    column("status", Text),
)

_holder = aliased(User, name="holder")
_granter = aliased(User, name="granter")

# Câmpurile după care se poate sorta lista (`sort=câmp,asc|desc`).
SORTABLE_COLUMNS: dict[str, Any] = {
    "userName": _holder.name,
    "level": CERTIFICATION_STATUSES.c.level,
    "grantedAt": CERTIFICATION_STATUSES.c.granted_at,
    "expiresAt": CERTIFICATION_STATUSES.c.expires_at,
}


@dataclass(frozen=True)
class CertificationFilter:
    """Filtrele și sortarea certificărilor unei resurse.

    `statuses` păstrează doar stările date, iar `query` caută în numele și e-mailul utilizatorului.
    """

    resource_id: int
    statuses: tuple[str, ...] = ()
    query: str | None = None
    sort_field: str = "userName"
    descending: bool = False


class CertificationRepository:
    """Citește și scrie certificările în PostgreSQL.

    Args:
        session: Sesiunea SQLAlchemy a cererii curente.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def find_page(
        self, certification_filter: CertificationFilter, page: int, size: int
    ) -> tuple[Sequence[RowMapping], int]:
        """Întoarce o pagină de certificări, cu starea lor, și numărul total."""
        statement = self._filtered(certification_filter)
        total = self._session.scalar(select(func.count()).select_from(statement.subquery()))
        sort_column = SORTABLE_COLUMNS[certification_filter.sort_field]
        order = sort_column.desc() if certification_filter.descending else sort_column.asc()
        rows = (
            self._session.execute(
                statement.order_by(order, CERTIFICATION_STATUSES.c.id)
                .offset(page * size)
                .limit(size)
            )
            .mappings()
            .all()
        )
        return rows, total or 0

    def find_row(self, certification_id: int) -> RowMapping | None:
        """Întoarce certificarea cu starea ei și numele celor implicați, pentru răspuns."""
        statement = _with_people().where(CERTIFICATION_STATUSES.c.id == certification_id)
        return self._session.execute(statement).mappings().first()

    def find(self, resource_id: int, certification_id: int) -> Certification | None:
        """Întoarce certificarea, doar dacă e pentru resursa dată."""
        statement = select(Certification).where(
            Certification.id == certification_id, Certification.resource_id == resource_id
        )
        return self._session.scalars(statement).first()

    def has_open_certification(self, user_id: int, resource_id: int) -> bool:
        """Verifică dacă utilizatorul are deja o certificare nerevocată pentru resursă."""
        statement = select(Certification.id).where(
            Certification.user_id == user_id,
            Certification.resource_id == resource_id,
            Certification.revoked_at.is_(None),
        )
        return self._session.scalar(statement.limit(1)) is not None

    def find_user(self, user_id: int) -> User | None:
        """Întoarce utilizatorul cu id-ul dat sau `None`."""
        return self._session.get(User, user_id)

    def find_resource(self, resource_id: int) -> Resource | None:
        """Întoarce resursa nestearsă cu id-ul dat sau `None`."""
        statement = select(Resource).where(
            Resource.id == resource_id, Resource.deleted_at.is_(None)
        )
        return self._session.scalars(statement).first()

    def add(self, certification: Certification) -> None:
        """Adaugă o certificare și obține id-ul ei, înainte de notificări."""
        self._session.add(certification)
        self._session.flush()

    def commit(self) -> None:
        """Salvează certificarea împreună cu notificările ei."""
        self._session.commit()

    @staticmethod
    def _filtered(certification_filter: CertificationFilter) -> Select[tuple[object, ...]]:
        statement = _with_people().where(
            CERTIFICATION_STATUSES.c.resource_id == certification_filter.resource_id
        )
        if certification_filter.statuses:
            statement = statement.where(
                CERTIFICATION_STATUSES.c.status.in_(certification_filter.statuses)
            )
        if certification_filter.query:
            pattern = f"%{certification_filter.query}%"
            statement = statement.where(
                or_(_holder.name.ilike(pattern), _holder.email.ilike(pattern))
            )
        return statement


def _with_people() -> Select[tuple[object, ...]]:
    """Certificările cu starea lor, utilizatorul certificat, resursa și cel care a acordat-o."""
    cs = CERTIFICATION_STATUSES.c
    return (
        select(
            cs.id,
            cs.level,
            cs.status,
            cs.granted_at,
            cs.expires_at,
            cs.revoked_at,
            cs.revoke_reason,
            _holder.id.label("user_id"),
            _holder.name.label("user_name"),
            _holder.email.label("user_email"),
            Resource.id.label("resource_id"),
            Resource.name.label("resource_name"),
            _granter.id.label("granted_by_id"),
            _granter.name.label("granted_by_name"),
            _granter.email.label("granted_by_email"),
        )
        .join(_holder, _holder.id == cs.user_id)
        .join(Resource, Resource.id == cs.resource_id)
        .join(_granter, _granter.id == cs.granted_by)
    )
