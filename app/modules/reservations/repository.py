from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import Select, exists, func, literal, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.certifications.models import Certification
from app.modules.maintenance.models import MaintenanceBlock
from app.modules.notifications.models import Notification, NotificationChannel, NotificationType
from app.modules.projects.models import Project, TeamMember
from app.modules.reservations.models import Reservation, ReservationStatus
from app.modules.resources.models import Resource
from app.modules.settings.store import SettingsStore
from app.modules.users.models import User

# Rezervările care ocupă resursa în calendar: cererile în așteptare, rezervările confirmate și
# cele în desfășurare (aceleași stări ca în constrângerea `reservations_no_overlap`).
BLOCKING_RESERVATION_STATUSES = (
    ReservationStatus.PENDING,
    ReservationStatus.PENDING_ADMIN,
    ReservationStatus.CONFIRMED,
    ReservationStatus.IN_PROGRESS,
)

# Blocările de mentenanță care ocupă resursa (programate sau în curs).
BLOCKING_MAINTENANCE_STATUSES = ("SCHEDULED", "ACTIVE")

NO_OVERLAP_CONSTRAINT = "reservations_no_overlap"

# Câte zile în avans se poate face o cerere (KAN-244).
MAX_ADVANCE_SETTING = "reservations.maxAdvanceDays"

# Cererile care așteaptă o decizie: ocupă intervalul, dar nu consumă încă din buget.
PENDING_RESERVATION_STATUSES = (ReservationStatus.PENDING, ReservationStatus.PENDING_ADMIN)

# Orele rămase din bugetul proiectului, după vederea `project_budgets`.
REMAINING_HOURS_QUERY = text("SELECT remaining_hours FROM project_budgets WHERE id = :project_id")


class OverlapError(Exception):
    """Constrângerea `reservations_no_overlap` a respins rezervarea (cereri simultane)."""


# Câmpurile după care se poate sorta lista „Rezervările mele” (`sort=câmp,asc|desc`).
SORTABLE_COLUMNS = {
    "id": Reservation.id,
    "start": Reservation.start_at,
    "end": Reservation.end_at,
    "status": Reservation.status,
    "createdAt": Reservation.created_at,
}


@dataclass(frozen=True)
class ReservationFilter:
    """Filtrele și sortarea rezervărilor unui utilizator.

    `starts_before` păstrează rezervările care încep înainte de acel moment (parametrul `to`),
    iar `ends_after` pe cele care se termină după el (parametrul `from`), deci rămân toate
    rezervările care se suprapun cu intervalul cerut.
    """

    requester_id: int
    statuses: tuple[str, ...] = ()
    ends_after: datetime | None = None
    starts_before: datetime | None = None
    sort_field: str = "start"
    descending: bool = True


class ReservationRepository:
    """Citește și scrie rezervările în PostgreSQL.

    Args:
        session: Sesiunea SQLAlchemy a cererii curente.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def count_starting_between(
        self, start: datetime, end: datetime, statuses: Sequence[str]
    ) -> int:
        """Numărul rezervărilor cu statusurile date care încep în intervalul `[start, end)`."""
        statement = select(func.count(Reservation.id)).where(
            Reservation.start_at >= start,
            Reservation.start_at < end,
            Reservation.status.in_(statuses),
        )
        return self._session.scalar(statement) or 0

    def find_user(self, user_id: int) -> User | None:
        """Întoarce utilizatorul cu id-ul dat sau `None`."""
        return self._session.get(User, user_id)

    def find_by_id(self, reservation_id: int) -> Reservation | None:
        """Întoarce rezervarea cu id-ul dat, cu resursa, proiectul și aprobările, sau `None`."""
        return self._session.get(Reservation, reservation_id)

    def find_by_id_for_update(self, reservation_id: int) -> Reservation | None:
        """Ca `find_by_id`, dar blochează rândul până la commit.

        Astfel, o anulare și o aprobare trimise în același timp nu pot schimba amândouă
        statusul pornind de la aceeași stare.
        """
        statement = (
            select(Reservation)
            .where(Reservation.id == reservation_id)
            .with_for_update(of=Reservation)
            .execution_options(populate_existing=True)
        )
        return self._session.scalars(statement).first()

    def find_project(self, project_id: int, *, for_update: bool = False) -> Project | None:
        """Întoarce proiectul cu id-ul dat, cu echipa lui, sau `None`.

        Cu `for_update`, rândul proiectului rămâne blocat până la commit: cererile simultane
        din același proiect verifică bugetul una după alta, chiar dacă sunt pe resurse diferite.
        """
        if not for_update:
            return self._session.get(Project, project_id)
        statement = (
            select(Project)
            .where(Project.id == project_id)
            .with_for_update(of=Project)
            .execution_options(populate_existing=True)
        )
        return self._session.scalars(statement).first()

    def is_team_member(self, team_id: int, user_id: int) -> bool:
        """Dacă utilizatorul face parte din echipă."""
        statement = select(
            exists().where(TeamMember.team_id == team_id, TeamMember.user_id == user_id)
        )
        return bool(self._session.scalar(statement))

    def certification_level(self, user_id: int, resource_id: int, valid_on: date) -> int | None:
        """Cel mai mare nivel de certificare nerevocată, valabilă în ziua dată, sau `None`."""
        statement = select(func.max(Certification.level)).where(
            Certification.user_id == user_id,
            Certification.resource_id == resource_id,
            Certification.revoked_at.is_(None),
            (Certification.expires_at.is_(None)) | (Certification.expires_at >= valid_on),
        )
        return self._session.scalar(statement)

    def max_advance_days(self) -> int:
        """Cu câte zile înainte se poate rezerva (setarea `reservations.maxAdvanceDays`)."""
        return SettingsStore(self._session).positive_int(MAX_ADVANCE_SETTING)

    def remaining_hours(self, project_id: int) -> Decimal:
        """Orele rămase din bugetul proiectului (rezervările confirmate, în curs și încheiate)."""
        remaining = self._session.scalar(REMAINING_HOURS_QUERY, {"project_id": project_id})
        return remaining if remaining is not None else Decimal(0)

    def pending_hours(self, project_id: int, now: datetime) -> Decimal:
        """Orele cererilor proiectului care așteaptă încă o decizie și nu au început (KAN-242).

        Ele nu intră în `project_budgets`, dar ar consuma bugetul dacă ar fi aprobate.
        """
        statement = select(func.coalesce(func.sum(Reservation.hours), 0)).where(
            Reservation.project_id == project_id,
            Reservation.status.in_(PENDING_RESERVATION_STATUSES),
            Reservation.start_at > now,
        )
        return Decimal(self._session.scalar(statement) or 0)

    def overlaps_reservation(
        self, resource_id: int, start: datetime, end: datetime, margin_minutes: int = 0
    ) -> bool:
        """Dacă `[start, end)` atinge o rezervare care ocupă resursa.

        Intervalul se lărgește cu `margin_minutes` în ambele părți: cu marja egală cu pauza, o
        distanță exact egală cu pauza e permisă.
        """
        margin = timedelta(minutes=margin_minutes)
        statement = select(
            exists().where(
                Reservation.resource_id == resource_id,
                Reservation.status.in_(BLOCKING_RESERVATION_STATUSES),
                Reservation.start_at < end + margin,
                Reservation.end_at > start - margin,
            )
        )
        return bool(self._session.scalar(statement))

    def overlaps_maintenance(self, resource_id: int, start: datetime, end: datetime) -> bool:
        """Dacă `[start, end)` se suprapune cu o mentenanță neanulată a resursei.

        O mentenanță încheiată ține până la `ended_at`, iar una fără sfârșit, la nesfârșit.
        """
        maintenance_end = func.coalesce(
            MaintenanceBlock.ended_at,
            MaintenanceBlock.end_at,
            literal("infinity").cast(MaintenanceBlock.end_at.type),
        )
        statement = select(
            exists().where(
                MaintenanceBlock.resource_id == resource_id,
                MaintenanceBlock.status != "CANCELLED",
                MaintenanceBlock.start_at < end,
                maintenance_end > start,
            )
        )
        return bool(self._session.scalar(statement))

    def add_and_flush(self, reservation: Reservation) -> None:
        """Trimite rezervarea nouă în baza de date (fără commit), ca să primească id-ul.

        Raises:
            OverlapError: O cerere simultană a ocupat între timp intervalul.
        """
        self._session.add(reservation)
        try:
            self._session.flush()
        except IntegrityError as error:
            self._session.rollback()
            diag = getattr(error.orig, "diag", None)
            if getattr(diag, "constraint_name", None) == NO_OVERLAP_CONSTRAINT:
                raise OverlapError from error
            raise

    def commit(self) -> None:
        """Salvează modificările."""
        self._session.commit()

    def rollback(self) -> None:
        """Anulează modificările și eliberează blocările tranzacției."""
        self._session.rollback()

    def add_notifications(self, notifications: Sequence[Notification]) -> None:
        """Adaugă notificările; se salvează la următorul commit."""
        self._session.add_all(notifications)

    def commit_and_refresh(self, reservation: Reservation) -> None:
        """Salvează modificările și reîncarcă rezervarea."""
        self._session.commit()
        self._session.refresh(reservation)

    def find_lab_resources(
        self, location_prefix: str, category_id: int | None
    ) -> Sequence[Resource]:
        """Resursele din catalog a căror locație începe cu textul dat, fără cele defecte.

        Potrivirea nu ține cont de majuscule: „corp c” găsește sălile C204, C206 din „Corp C”.
        """
        pattern = location_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        statement = select(Resource).where(
            Resource.deleted_at.is_(None),
            Resource.status != "FAULTY",
            Resource.location.ilike(f"{pattern}%", escape="\\"),
        )
        if category_id is not None:
            statement = statement.where(Resource.category_id == category_id)
        return self._session.scalars(statement.order_by(Resource.name, Resource.id)).all()

    def find_resource(self, resource_id: int, *, for_update: bool = False) -> Resource | None:
        """Întoarce resursa din catalog (nestearsă) cu id-ul dat, cu regulile ei, sau `None`.

        Cu `for_update`, rândul resursei rămâne blocat până la commit: cererile simultane
        pentru aceeași resursă se verifică una după alta (suprapunerea și pauza).
        """
        statement = select(Resource).where(
            Resource.id == resource_id, Resource.deleted_at.is_(None)
        )
        if for_update:
            statement = statement.with_for_update(of=Resource).execution_options(
                populate_existing=True
            )
        return self._session.scalars(statement).first()

    def find_similar_resources(self, resource: Resource) -> Sequence[Resource]:
        """Celelalte resurse active din catalog, din aceeași categorie, după id."""
        statement = (
            select(Resource)
            .where(
                Resource.category_id == resource.category_id,
                Resource.id != resource.id,
                Resource.status == "ACTIVE",
                Resource.deleted_at.is_(None),
            )
            .order_by(Resource.id)
        )
        return self._session.scalars(statement).all()

    def busy_intervals(
        self, resource_ids: Sequence[int], start: datetime, end: datetime
    ) -> dict[int, list[tuple[datetime, datetime, bool]]]:
        """Intervalele care ocupă resursele date și ating `[start, end)`.

        Fiecare interval are forma `(început, sfârșit, este_rezervare)`: pauza dintre rezervări
        se aplică doar rezervărilor, nu și mentenanțelor. Regulile sunt cele de la
        `overlaps_reservation` și `overlaps_maintenance`.
        """
        busy: dict[int, list[tuple[datetime, datetime, bool]]] = {
            resource_id: [] for resource_id in resource_ids
        }
        reservations = self._session.execute(
            select(Reservation.resource_id, Reservation.start_at, Reservation.end_at).where(
                Reservation.resource_id.in_(resource_ids),
                Reservation.status.in_(BLOCKING_RESERVATION_STATUSES),
                Reservation.start_at < end,
                Reservation.end_at > start,
            )
        )
        for resource_id, busy_start, busy_end in reservations:
            busy[resource_id].append((busy_start, busy_end, True))
        maintenance_end = func.coalesce(
            MaintenanceBlock.ended_at,
            MaintenanceBlock.end_at,
            literal("infinity").cast(MaintenanceBlock.end_at.type),
        )
        # Sfârșitul se citește fără `infinity`, pe care psycopg nu-l poate întoarce ca datetime.
        maintenance = self._session.execute(
            select(
                MaintenanceBlock.resource_id,
                MaintenanceBlock.start_at,
                func.coalesce(MaintenanceBlock.ended_at, MaintenanceBlock.end_at),
            ).where(
                MaintenanceBlock.resource_id.in_(resource_ids),
                MaintenanceBlock.status != "CANCELLED",
                MaintenanceBlock.start_at < end,
                maintenance_end > start,
            )
        )
        for resource_id, busy_start, busy_end in maintenance:
            busy[resource_id].append((busy_start, busy_end or end, False))
        return busy

    def find_blocking_reservations(
        self, resource_id: int, start: datetime, end: datetime
    ) -> Sequence[Reservation]:
        """Întoarce rezervările care ocupă resursa și se suprapun cu intervalul `[start, end)`."""
        statement = select(Reservation).where(
            Reservation.resource_id == resource_id,
            Reservation.status.in_(BLOCKING_RESERVATION_STATUSES),
            Reservation.start_at < end,
            Reservation.end_at > start,
        )
        return self._session.scalars(statement).all()

    def find_blocking_maintenance(
        self, resource_id: int, start: datetime, end: datetime
    ) -> Sequence[MaintenanceBlock]:
        """Întoarce blocările de mentenanță care se suprapun cu intervalul `[start, end)`.

        O blocare fără sfârșit (durată nedeterminată) ține până la anulare sau încheiere.
        """
        statement = select(MaintenanceBlock).where(
            MaintenanceBlock.resource_id == resource_id,
            MaintenanceBlock.status.in_(BLOCKING_MAINTENANCE_STATUSES),
            MaintenanceBlock.start_at < end,
            or_(MaintenanceBlock.end_at.is_(None), MaintenanceBlock.end_at > start),
        )
        return self._session.scalars(statement).all()

    def find_page(
        self, reservation_filter: ReservationFilter, page: int, size: int
    ) -> tuple[Sequence[Reservation], int]:
        """Întoarce o pagină de rezervări și numărul total al celor care trec de filtre."""
        statement = self._filtered(reservation_filter)
        total = self._session.scalar(select(func.count()).select_from(statement.subquery())) or 0
        column = SORTABLE_COLUMNS[reservation_filter.sort_field]
        if reservation_filter.descending:
            order = (column.desc(), Reservation.id.desc())
        else:
            order = (column.asc(), Reservation.id.asc())
        items = self._session.scalars(
            statement.order_by(*order).offset(page * size).limit(size)
        ).all()
        return items, total

    @staticmethod
    def _filtered(reservation_filter: ReservationFilter) -> Select[Reservation]:
        statement = select(Reservation).where(
            Reservation.requester_id == reservation_filter.requester_id
        )
        if reservation_filter.statuses:
            statement = statement.where(Reservation.status.in_(reservation_filter.statuses))
        if reservation_filter.ends_after is not None:
            statement = statement.where(Reservation.end_at > reservation_filter.ends_after)
        if reservation_filter.starts_before is not None:
            statement = statement.where(Reservation.start_at < reservation_filter.starts_before)
        return statement

    def lock_missed_check_ins(self, now: datetime) -> Sequence[Reservation]:
        """Rezervările confirmate al căror termen de check-in a trecut, blocate până la commit.

        Rândurile blocate deja (un check-in sau o anulare în curs) se sar; dacă rămân
        confirmate, le preia rularea următoare a jobului.
        """
        statement = (
            select(Reservation)
            .where(
                Reservation.status == ReservationStatus.CONFIRMED,
                Reservation.check_in_deadline < now,
            )
            .order_by(Reservation.id)
            .with_for_update(of=Reservation, skip_locked=True)
        )
        return self._session.scalars(statement).all()

    def lock_expired_pending(self, now: datetime) -> Sequence[Reservation]:
        """Cererile în așteptare al căror interval a început, blocate până la commit (KAN-243).

        Rândurile blocate deja (o decizie sau o anulare în curs) se sar; dacă rămân în
        așteptare, le preia rularea următoare a jobului.
        """
        statement = (
            select(Reservation)
            .where(
                Reservation.status.in_(
                    (ReservationStatus.PENDING, ReservationStatus.PENDING_ADMIN)
                ),
                Reservation.start_at <= now,
            )
            .order_by(Reservation.id)
            .with_for_update(of=Reservation, skip_locked=True)
        )
        return self._session.scalars(statement).all()

    def lock_ended_in_progress(self, now: datetime) -> Sequence[Reservation]:
        """Rezervările în desfășurare al căror interval s-a terminat, blocate până la commit."""
        statement = (
            select(Reservation)
            .where(
                Reservation.status == ReservationStatus.IN_PROGRESS,
                Reservation.end_at <= now,
            )
            .order_by(Reservation.id)
            .with_for_update(of=Reservation, skip_locked=True)
        )
        return self._session.scalars(statement).all()

    def lock_confirmed_starting(self, now: datetime, until: datetime) -> Sequence[Reservation]:
        """Rezervările confirmate care încep după `now`, până la `until`, blocate până la commit.

        Două rulări simultane ale jobului nu pot trimite astfel același reminder de două ori.
        """
        statement = (
            select(Reservation)
            .where(
                Reservation.status == ReservationStatus.CONFIRMED,
                Reservation.start_at > now,
                Reservation.start_at <= until,
            )
            .order_by(Reservation.id)
            .with_for_update(of=Reservation, skip_locked=True)
        )
        return self._session.scalars(statement).all()

    def last_reminders(self, reservation_ids: Sequence[int]) -> dict[int, datetime]:
        """Momentul ultimului reminder din aplicație al fiecărei rezervări care are unul."""
        if not reservation_ids:
            return {}
        statement = (
            select(Notification.reservation_id, func.max(Notification.created_at))
            .where(
                Notification.reservation_id.in_(reservation_ids),
                Notification.type == NotificationType.RESERVATION_REMINDER,
                Notification.channel == NotificationChannel.IN_APP,
            )
            .group_by(Notification.reservation_id)
        )
        return {
            int(reservation_id): sent_at
            for reservation_id, sent_at in self._session.execute(statement)
            if reservation_id is not None
        }
