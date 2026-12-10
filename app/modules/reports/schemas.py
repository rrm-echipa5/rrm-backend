"""Schemele JSON ale rapoartelor de utilizare și ore pe proiecte (KAN-221)."""

from datetime import date, datetime

from pydantic import Field

from app.modules.resources.schemas import ApiModel


class WeeklyUsagePoint(ApiModel):
    """Un punct din seria săptămânală pentru graficul de utilizare."""

    week_start: date
    booked_hours: float
    reservations_count: int
    no_show_count: int


class ResourceUsageItem(ApiModel):
    """Metricile de utilizare ale unei resurse în perioada cerută."""

    resource_id: int
    resource_name: str
    category_id: int
    category_name: str
    booked_hours: float
    maintenance_hours: float
    available_hours: float
    utilization_rate: float
    confirmed_count: int
    no_show_count: int
    no_show_rate: float


class ResourceUsageReport(ApiModel):
    """Raportul de utilizare a resurselor (`GET /reports/resource-usage`)."""

    period_from: datetime = Field(serialization_alias="from")
    period_to: datetime = Field(serialization_alias="to")
    total_booked_hours: float
    total_available_hours: float
    average_utilization_rate: float
    total_confirmed_count: int
    total_no_show_count: int
    overall_no_show_rate: float
    resources: list[ResourceUsageItem]
    weekly_series: list[WeeklyUsagePoint]


class ProjectHoursItem(ApiModel):
    """Orele bugetate, consumate și rămase pentru un proiect."""

    project_id: int
    project_title: str
    budget_hours: float
    period_hours: float
    used_hours: float
    remaining_hours: float
    reservations_count: int


class TeamProjectHours(ApiModel):
    """Gruparea orelor pe proiecte la nivel de echipă."""

    team_id: int
    team_name: str
    total_budget_hours: float
    total_period_hours: float
    total_used_hours: float
    total_remaining_hours: float
    projects: list[ProjectHoursItem]


class ProjectHoursReport(ApiModel):
    """Raportul orelor pe proiecte și echipe (`GET /reports/project-hours`)."""

    period_from: datetime = Field(serialization_alias="from")
    period_to: datetime = Field(serialization_alias="to")
    total_budget_hours: float
    total_period_hours: float
    total_used_hours: float
    total_remaining_hours: float
    teams: list[TeamProjectHours]
