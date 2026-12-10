"""Logica de autorizare și asamblare pentru rapoartele de utilizare (KAN-221)."""

from datetime import datetime, timedelta
from decimal import Decimal

from app.core.errors import FieldError, ForbiddenError, ValidationFailedError
from app.modules.reports.repository import (
    ProjectHoursQuery,
    ProjectHoursRow,
    ReportsRepository,
    ResourceUsageQuery,
)
from app.modules.reports.schemas import (
    ProjectHoursItem,
    ProjectHoursReport,
    ResourceUsageItem,
    ResourceUsageReport,
    TeamProjectHours,
    WeeklyUsagePoint,
)
from app.modules.users.models import Role

MAX_REPORT_DAYS = 366


def _round2(value: float | Decimal) -> float:
    return round(float(value), 2)


def _rate(numerator: float, denominator: float) -> float:
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 4)


def validate_period(period_from: datetime, period_to: datetime) -> None:
    """Validează intervalul raportului: `to > from` și cel mult 12 luni (366 zile)."""
    if period_to <= period_from:
        raise ValidationFailedError(
            [FieldError(field="to", message="Sfârșitul intervalului trebuie să fie după început.")]
        )
    if period_to - period_from > timedelta(days=MAX_REPORT_DAYS):
        raise ValidationFailedError(
            [FieldError(field="to", message="Perioada raportului poate avea cel mult 12 luni.")]
        )


def _group_by_team(rows: list[ProjectHoursRow]) -> list[TeamProjectHours]:
    grouped: dict[int, tuple[str, list[ProjectHoursItem]]] = {}
    for row in rows:
        item = ProjectHoursItem(
            project_id=row.project_id,
            project_title=row.project_title,
            budget_hours=_round2(row.budget_hours),
            period_hours=_round2(row.period_hours),
            used_hours=_round2(row.used_hours),
            remaining_hours=_round2(row.remaining_hours),
            reservations_count=row.reservations_count,
        )
        if row.team_id not in grouped:
            grouped[row.team_id] = (row.team_name, [])
        grouped[row.team_id][1].append(item)

    return [
        TeamProjectHours(
            team_id=team_id,
            team_name=team_name,
            total_budget_hours=_round2(sum(p.budget_hours for p in items)),
            total_period_hours=_round2(sum(p.period_hours for p in items)),
            total_used_hours=_round2(sum(p.used_hours for p in items)),
            total_remaining_hours=_round2(sum(p.remaining_hours for p in items)),
            projects=items,
        )
        for team_id, (team_name, items) in grouped.items()
    ]


class ReportsService:
    """Serviciul rapoartelor de utilizare și ore pe proiecte, cu filtrare pe rol."""

    def __init__(self, repository: ReportsRepository, current_user_id: int) -> None:
        self._repository = repository
        self._current_user_id = current_user_id

    def _resource_usage_scope(self, resource_id: int | None) -> tuple[int | None, int | None]:
        user = self._repository.find_user(self._current_user_id)
        if user is None:
            raise ForbiddenError("Nu ai acces la rapoarte.")
        if user.role == Role.SYSTEM_ADMIN:
            return None, None
        if user.role == Role.RESOURCE_ADMIN:
            if resource_id is not None:
                admin_id = self._repository.resource_administrator_id(resource_id)
                if admin_id is not None and admin_id != user.id:
                    raise ForbiddenError(
                        "Poți genera rapoarte doar pentru resursele administrate."
                    )
            return user.id, None
        if user.role == Role.RESEARCHER and self._repository.coordinated_team_ids(user.id):
            return None, user.id
        raise ForbiddenError(
            "Doar administratorii și coordonatorii de echipă au acces la rapoarte."
        )

    def _project_hours_scope(self, team_id: int | None, project_id: int | None) -> int | None:
        user = self._repository.find_user(self._current_user_id)
        if user is None:
            raise ForbiddenError("Nu ai acces la rapoarte.")
        if user.role == Role.SYSTEM_ADMIN:
            return None
        if user.role == Role.RESEARCHER:
            teams = self._repository.coordinated_team_ids(user.id)
            if not teams:
                raise ForbiddenError("Doar coordonatorii de echipă și administratorii au acces.")
            if team_id is not None and team_id not in teams:
                raise ForbiddenError("Poți genera rapoarte doar pentru echipele coordonate.")
            if project_id is not None:
                proj_team = self._repository.project_team_id(project_id)
                if proj_team is not None and proj_team not in teams:
                    raise ForbiddenError(
                        "Poți genera rapoarte doar pentru proiectele echipelor tale."
                    )
            return user.id
        raise ForbiddenError(
            "Doar administratorul de sistem și coordonatorii de echipă "
            "pot vedea orele pe proiecte."
        )

    def resource_usage_report(
        self,
        period_from: datetime,
        period_to: datetime,
        category_id: int | None = None,
        resource_id: int | None = None,
    ) -> ResourceUsageReport:
        """Calculează raportul de utilizare a resurselor și seria săptămânală."""
        validate_period(period_from, period_to)
        admin_id, coordinator_id = self._resource_usage_scope(resource_id)
        query = ResourceUsageQuery(
            period_from=period_from,
            period_to=period_to,
            category_id=category_id,
            resource_id=resource_id,
            administrator_id=admin_id,
            coordinator_id=coordinator_id,
        )
        period_hours = (period_to - period_from).total_seconds() / 3600.0
        rows = self._repository.resource_usage(query)
        weekly = self._repository.weekly_usage(query)

        items: list[ResourceUsageItem] = []
        for row in rows:
            booked = _round2(row.booked_hours)
            maint = _round2(row.maintenance_hours)
            available = _round2(max(0.0, period_hours - maint))
            items.append(
                ResourceUsageItem(
                    resource_id=row.resource_id,
                    resource_name=row.resource_name,
                    category_id=row.category_id,
                    category_name=row.category_name,
                    booked_hours=booked,
                    maintenance_hours=maint,
                    available_hours=available,
                    utilization_rate=_rate(booked, available),
                    confirmed_count=row.confirmed_count,
                    no_show_count=row.no_show_count,
                    no_show_rate=_rate(row.no_show_count, row.confirmed_count),
                )
            )

        total_booked = _round2(sum(item.booked_hours for item in items))
        total_available = _round2(sum(item.available_hours for item in items))
        total_confirmed = sum(item.confirmed_count for item in items)
        total_no_show = sum(item.no_show_count for item in items)
        return ResourceUsageReport(
            period_from=period_from,
            period_to=period_to,
            total_booked_hours=total_booked,
            total_available_hours=total_available,
            average_utilization_rate=_rate(total_booked, total_available),
            total_confirmed_count=total_confirmed,
            total_no_show_count=total_no_show,
            overall_no_show_rate=_rate(total_no_show, total_confirmed),
            resources=items,
            weekly_series=[
                WeeklyUsagePoint(
                    week_start=point.week_start,
                    booked_hours=_round2(point.booked_hours),
                    reservations_count=point.reservations_count,
                    no_show_count=point.no_show_count,
                )
                for point in weekly
            ],
        )

    def project_hours_report(
        self,
        period_from: datetime,
        period_to: datetime,
        team_id: int | None = None,
        project_id: int | None = None,
    ) -> ProjectHoursReport:
        """Calculează orele bugetate, consumate și rămase, grupate pe echipe."""
        validate_period(period_from, period_to)
        coordinator_id = self._project_hours_scope(team_id, project_id)
        rows = self._repository.project_hours(
            ProjectHoursQuery(
                period_from=period_from,
                period_to=period_to,
                team_id=team_id,
                project_id=project_id,
                coordinator_id=coordinator_id,
            )
        )
        teams = _group_by_team(rows)
        return ProjectHoursReport(
            period_from=period_from,
            period_to=period_to,
            total_budget_hours=_round2(sum(team.total_budget_hours for team in teams)),
            total_period_hours=_round2(sum(team.total_period_hours for team in teams)),
            total_used_hours=_round2(sum(team.total_used_hours for team in teams)),
            total_remaining_hours=_round2(sum(team.total_remaining_hours for team in teams)),
            teams=teams,
        )
