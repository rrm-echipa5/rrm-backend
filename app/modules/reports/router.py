"""Routerul FastAPI pentru rapoartele de utilizare și ore pe proiecte (KAN-221)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.auth.dependencies import CurrentUser
from app.modules.reports.repository import ReportsRepository
from app.modules.reports.schemas import ProjectHoursReport, ResourceUsageReport
from app.modules.reports.service import ReportsService
from app.modules.resources.router import PROBLEM_RESPONSES

router = APIRouter(prefix="/reports", tags=["Rapoarte"])


def get_reports_service(
    session: Annotated[Session, Depends(get_session)],
    user: CurrentUser,
) -> ReportsService:
    """Construiește serviciul de rapoarte pentru utilizatorul autentificat."""
    return ReportsService(ReportsRepository(session), user.id)


Service = Annotated[ReportsService, Depends(get_reports_service)]


@router.get("/resource-usage", responses=PROBLEM_RESPONSES)
def get_resource_usage_report(
    service: Service,
    from_: Annotated[AwareDatetime, Query(alias="from", description="Începutul perioadei.")],
    to: Annotated[AwareDatetime, Query(description="Sfârșitul perioadei (maxim 12 luni).")],
    category_id: Annotated[int | None, Query(alias="categoryId", ge=1)] = None,
    resource_id: Annotated[int | None, Query(alias="resourceId", ge=1)] = None,
) -> ResourceUsageReport:
    """Raportul de utilizare a resurselor: ore rezervate, disponibile, rata și no-show."""
    return service.resource_usage_report(
        period_from=from_,
        period_to=to,
        category_id=category_id,
        resource_id=resource_id,
    )


@router.get("/project-hours", responses=PROBLEM_RESPONSES)
def get_project_hours_report(
    service: Service,
    from_: Annotated[AwareDatetime, Query(alias="from", description="Începutul perioadei.")],
    to: Annotated[AwareDatetime, Query(description="Sfârșitul perioadei (maxim 12 luni).")],
    team_id: Annotated[int | None, Query(alias="teamId", ge=1)] = None,
    project_id: Annotated[int | None, Query(alias="projectId", ge=1)] = None,
) -> ProjectHoursReport:
    """Raportul orelor bugetate, consumate și rămase, grupate pe echipe și proiecte."""
    return service.project_hours_report(
        period_from=from_,
        period_to=to,
        team_id=team_id,
        project_id=project_id,
    )
