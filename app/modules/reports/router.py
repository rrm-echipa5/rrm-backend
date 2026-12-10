"""Routerul FastAPI pentru rapoarte și exportul lor în Excel/PDF (KAN-221, KAN-222)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from pydantic import AwareDatetime
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.auth.dependencies import CurrentUser
from app.modules.reports.exporters import (
    PDF_MEDIA_TYPE,
    XLSX_MEDIA_TYPE,
    ReportFormat,
    ReportTable,
    build_pdf,
    build_xlsx,
    filename_for,
    project_hours_table,
    resource_usage_table,
)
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


def _export_response(table: ReportTable, fmt: ReportFormat) -> Response:
    name = filename_for(table, fmt)
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    if fmt == ReportFormat.XLSX:
        return Response(content=build_xlsx(table), media_type=XLSX_MEDIA_TYPE, headers=headers)
    return Response(content=build_pdf(table), media_type=PDF_MEDIA_TYPE, headers=headers)


@router.get("/resource-usage", response_model=None, responses=PROBLEM_RESPONSES)
def get_resource_usage_report(
    service: Service,
    from_: Annotated[AwareDatetime, Query(alias="from", description="Începutul perioadei.")],
    to: Annotated[AwareDatetime, Query(description="Sfârșitul perioadei (maxim 12 luni).")],
    category_id: Annotated[int | None, Query(alias="categoryId", ge=1)] = None,
    resource_id: Annotated[int | None, Query(alias="resourceId", ge=1)] = None,
    fmt: Annotated[ReportFormat, Query(alias="format")] = ReportFormat.JSON,
) -> ResourceUsageReport | Response:
    """Raportul de utilizare a resurselor, în format `json`, `xlsx` sau `pdf`."""
    report = service.resource_usage_report(
        period_from=from_,
        period_to=to,
        category_id=category_id,
        resource_id=resource_id,
    )
    if fmt == ReportFormat.JSON:
        return report
    table = resource_usage_table(report, {"categoryId": category_id, "resourceId": resource_id})
    return _export_response(table, fmt)


@router.get("/project-hours", response_model=None, responses=PROBLEM_RESPONSES)
def get_project_hours_report(
    service: Service,
    from_: Annotated[AwareDatetime, Query(alias="from", description="Începutul perioadei.")],
    to: Annotated[AwareDatetime, Query(description="Sfârșitul perioadei (maxim 12 luni).")],
    team_id: Annotated[int | None, Query(alias="teamId", ge=1)] = None,
    project_id: Annotated[int | None, Query(alias="projectId", ge=1)] = None,
    fmt: Annotated[ReportFormat, Query(alias="format")] = ReportFormat.JSON,
) -> ProjectHoursReport | Response:
    """Raportul orelor pe proiecte și echipe, în format `json`, `xlsx` sau `pdf`."""
    report = service.project_hours_report(
        period_from=from_,
        period_to=to,
        team_id=team_id,
        project_id=project_id,
    )
    if fmt == ReportFormat.JSON:
        return report
    table = project_hours_table(report, {"teamId": team_id, "projectId": project_id})
    return _export_response(table, fmt)
