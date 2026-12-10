"""Interogări SQL agregate pentru rapoartele de utilizare și ore pe proiecte (KAN-221)."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import BigInteger, bindparam, select, text
from sqlalchemy.orm import Session

from app.modules.projects.models import Project, Team
from app.modules.resources.models import Resource
from app.modules.users.models import User


@dataclass(frozen=True)
class ResourceUsageRow:
    """Rezultatul agregat SQL pentru o resursă."""

    resource_id: int
    resource_name: str
    category_id: int
    category_name: str
    booked_hours: Decimal
    maintenance_hours: Decimal
    confirmed_count: int
    no_show_count: int


@dataclass(frozen=True)
class WeeklyUsageRow:
    """Rezultatul agregat SQL pentru o săptămână din seria graficului."""

    week_start: date
    booked_hours: Decimal
    reservations_count: int
    no_show_count: int


@dataclass(frozen=True)
class ProjectHoursRow:
    """Rezultatul agregat SQL pentru un proiect din vederea `project_budgets`."""

    team_id: int
    team_name: str
    project_id: int
    project_title: str
    budget_hours: Decimal
    period_hours: Decimal
    used_hours: Decimal
    remaining_hours: Decimal
    reservations_count: int


@dataclass(frozen=True)
class ResourceUsageQuery:
    """Filtrele deja autorizate pentru raportul de utilizare a resurselor."""

    period_from: datetime
    period_to: datetime
    category_id: int | None = None
    resource_id: int | None = None
    administrator_id: int | None = None
    coordinator_id: int | None = None


@dataclass(frozen=True)
class ProjectHoursQuery:
    """Filtrele deja autorizate pentru raportul de ore pe proiecte."""

    period_from: datetime
    period_to: datetime
    team_id: int | None = None
    project_id: int | None = None
    coordinator_id: int | None = None


_RESOURCE_USAGE_SQL = text(
    """
    WITH booked AS (
        SELECT
            r.resource_id,
            COALESCE(
                SUM(
                    EXTRACT(EPOCH FROM (
                        LEAST(r.end_at, :period_to) - GREATEST(r.start_at, :period_from)
                    )) / 3600.0
                ) FILTER (WHERE r.status IN ('CONFIRMED', 'IN_PROGRESS', 'COMPLETED')),
                0
            ) AS booked_hours,
            COUNT(*) FILTER (
                WHERE r.status IN ('CONFIRMED', 'IN_PROGRESS', 'COMPLETED', 'AUTO_CANCELLED')
            ) AS confirmed_count,
            COUNT(*) FILTER (WHERE r.status = 'AUTO_CANCELLED') AS no_show_count
        FROM reservations r
        JOIN projects p ON p.id = r.project_id
        JOIN teams t ON t.id = p.team_id
        WHERE r.start_at < :period_to
          AND r.end_at > :period_from
          AND (:coordinator_id IS NULL OR t.coordinator_id = :coordinator_id)
        GROUP BY r.resource_id
    ),
    maint AS (
        SELECT
            m.resource_id,
            COALESCE(
                SUM(
                    EXTRACT(EPOCH FROM (
                        LEAST(COALESCE(m.end_at, :period_to), :period_to)
                        - GREATEST(m.start_at, :period_from)
                    )) / 3600.0
                ),
                0
            ) AS maintenance_hours
        FROM maintenance_blocks m
        WHERE m.status IN ('SCHEDULED', 'ACTIVE', 'ENDED')
          AND m.start_at < :period_to
          AND COALESCE(m.end_at, :period_to) > :period_from
        GROUP BY m.resource_id
    )
    SELECT
        res.id AS resource_id,
        res.name AS resource_name,
        cat.id AS category_id,
        cat.name AS category_name,
        COALESCE(b.booked_hours, 0) AS booked_hours,
        COALESCE(m.maintenance_hours, 0) AS maintenance_hours,
        COALESCE(b.confirmed_count, 0) AS confirmed_count,
        COALESCE(b.no_show_count, 0) AS no_show_count
    FROM resources res
    JOIN resource_categories cat ON cat.id = res.category_id
    LEFT JOIN booked b ON b.resource_id = res.id
    LEFT JOIN maint m ON m.resource_id = res.id
    WHERE res.deleted_at IS NULL
      AND (:category_id IS NULL OR res.category_id = :category_id)
      AND (:resource_id IS NULL OR res.id = :resource_id)
      AND (:administrator_id IS NULL OR res.administrator_id = :administrator_id)
    ORDER BY res.name ASC, res.id ASC
    """
).bindparams(
    bindparam("category_id", type_=BigInteger),
    bindparam("resource_id", type_=BigInteger),
    bindparam("administrator_id", type_=BigInteger),
    bindparam("coordinator_id", type_=BigInteger),
)

_WEEKLY_USAGE_SQL = text(
    """
    SELECT
        DATE_TRUNC('week', r.start_at AT TIME ZONE 'Europe/Bucharest')::date AS week_start,
        COALESCE(
            SUM(
                EXTRACT(EPOCH FROM (
                    LEAST(r.end_at, :period_to) - GREATEST(r.start_at, :period_from)
                )) / 3600.0
            ) FILTER (WHERE r.status IN ('CONFIRMED', 'IN_PROGRESS', 'COMPLETED')),
            0
        ) AS booked_hours,
        COUNT(*) FILTER (
            WHERE r.status IN ('CONFIRMED', 'IN_PROGRESS', 'COMPLETED')
        ) AS reservations_count,
        COUNT(*) FILTER (WHERE r.status = 'AUTO_CANCELLED') AS no_show_count
    FROM reservations r
    JOIN resources res ON res.id = r.resource_id
    JOIN projects p ON p.id = r.project_id
    JOIN teams t ON t.id = p.team_id
    WHERE res.deleted_at IS NULL
      AND r.start_at < :period_to
      AND r.end_at > :period_from
      AND r.status IN ('CONFIRMED', 'IN_PROGRESS', 'COMPLETED', 'AUTO_CANCELLED')
      AND (:category_id IS NULL OR res.category_id = :category_id)
      AND (:resource_id IS NULL OR res.id = :resource_id)
      AND (:administrator_id IS NULL OR res.administrator_id = :administrator_id)
      AND (:coordinator_id IS NULL OR t.coordinator_id = :coordinator_id)
    GROUP BY week_start
    ORDER BY week_start ASC
    """
).bindparams(
    bindparam("category_id", type_=BigInteger),
    bindparam("resource_id", type_=BigInteger),
    bindparam("administrator_id", type_=BigInteger),
    bindparam("coordinator_id", type_=BigInteger),
)

_PROJECT_HOURS_SQL = text(
    """
    WITH period_usage AS (
        SELECT
            r.project_id,
            COALESCE(
                SUM(
                    EXTRACT(EPOCH FROM (
                        LEAST(r.end_at, :period_to) - GREATEST(r.start_at, :period_from)
                    )) / 3600.0
                ),
                0
            ) AS period_hours,
            COUNT(*) AS reservations_count
        FROM reservations r
        WHERE r.status IN ('CONFIRMED', 'IN_PROGRESS', 'COMPLETED')
          AND r.start_at < :period_to
          AND r.end_at > :period_from
        GROUP BY r.project_id
    )
    SELECT
        t.id AS team_id,
        t.name AS team_name,
        pb.id AS project_id,
        pb.title AS project_title,
        pb.budget_hours,
        COALESCE(pu.period_hours, 0) AS period_hours,
        pb.used_hours,
        pb.remaining_hours,
        COALESCE(pu.reservations_count, 0) AS reservations_count
    FROM project_budgets pb
    JOIN teams t ON t.id = pb.team_id
    LEFT JOIN period_usage pu ON pu.project_id = pb.id
    WHERE (:team_id IS NULL OR t.id = :team_id)
      AND (:project_id IS NULL OR pb.id = :project_id)
      AND (:coordinator_id IS NULL OR t.coordinator_id = :coordinator_id)
    ORDER BY t.name ASC, pb.title ASC, pb.id ASC
    """
).bindparams(
    bindparam("team_id", type_=BigInteger),
    bindparam("project_id", type_=BigInteger),
    bindparam("coordinator_id", type_=BigInteger),
)


class ReportsRepository:
    """Accesul agregat SQL pentru rapoartele de utilizare și ore pe proiecte."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def find_user(self, user_id: int) -> User | None:
        """Întoarce utilizatorul curent sau `None`."""
        return self._session.get(User, user_id)

    def coordinated_team_ids(self, user_id: int) -> set[int]:
        """Id-urile echipelor coordonate de utilizatorul dat."""
        rows = self._session.scalars(select(Team.id).where(Team.coordinator_id == user_id))
        return set(rows.all())

    def resource_administrator_id(self, resource_id: int) -> int | None:
        """Id-ul administratorului resursei, sau `None` dacă resursa nu există / e ștearsă."""
        return self._session.scalar(
            select(Resource.administrator_id).where(
                Resource.id == resource_id, Resource.deleted_at.is_(None)
            )
        )

    def project_team_id(self, project_id: int) -> int | None:
        """Id-ul echipei proiectului dat, sau `None` dacă proiectul nu există."""
        return self._session.scalar(select(Project.team_id).where(Project.id == project_id))

    def resource_usage(self, query: ResourceUsageQuery) -> list[ResourceUsageRow]:
        """Returnează utilizarea agregată în SQL pe fiecare resursă din filtru."""
        params = {
            "period_from": query.period_from,
            "period_to": query.period_to,
            "category_id": query.category_id,
            "resource_id": query.resource_id,
            "administrator_id": query.administrator_id,
            "coordinator_id": query.coordinator_id,
        }
        rows = self._session.execute(_RESOURCE_USAGE_SQL, params).mappings().all()
        return [
            ResourceUsageRow(
                resource_id=int(row["resource_id"]),
                resource_name=str(row["resource_name"]),
                category_id=int(row["category_id"]),
                category_name=str(row["category_name"]),
                booked_hours=Decimal(str(row["booked_hours"])),
                maintenance_hours=Decimal(str(row["maintenance_hours"])),
                confirmed_count=int(row["confirmed_count"]),
                no_show_count=int(row["no_show_count"]),
            )
            for row in rows
        ]

    def weekly_usage(self, query: ResourceUsageQuery) -> list[WeeklyUsageRow]:
        """Returnează seria agregată pe săptămâni pentru graficul de utilizare."""
        params = {
            "period_from": query.period_from,
            "period_to": query.period_to,
            "category_id": query.category_id,
            "resource_id": query.resource_id,
            "administrator_id": query.administrator_id,
            "coordinator_id": query.coordinator_id,
        }
        rows = self._session.execute(_WEEKLY_USAGE_SQL, params).mappings().all()
        return [
            WeeklyUsageRow(
                week_start=row["week_start"],
                booked_hours=Decimal(str(row["booked_hours"])),
                reservations_count=int(row["reservations_count"]),
                no_show_count=int(row["no_show_count"]),
            )
            for row in rows
        ]

    def project_hours(self, query: ProjectHoursQuery) -> list[ProjectHoursRow]:
        """Returnează orele pe proiecte și echipe, folosind vederea `project_budgets`."""
        params = {
            "period_from": query.period_from,
            "period_to": query.period_to,
            "team_id": query.team_id,
            "project_id": query.project_id,
            "coordinator_id": query.coordinator_id,
        }
        rows = self._session.execute(_PROJECT_HOURS_SQL, params).mappings().all()
        return [
            ProjectHoursRow(
                team_id=int(row["team_id"]),
                team_name=str(row["team_name"]),
                project_id=int(row["project_id"]),
                project_title=str(row["project_title"]),
                budget_hours=Decimal(str(row["budget_hours"])),
                period_hours=Decimal(str(row["period_hours"])),
                used_hours=Decimal(str(row["used_hours"])),
                remaining_hours=Decimal(str(row["remaining_hours"])),
                reservations_count=int(row["reservations_count"]),
            )
            for row in rows
        ]
