"""Endpoint-urile de mentenanță (KAN-95, KAN-96, KAN-97; tag-ul Mentenanță din `rrm-api.yaml`)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, status
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.auth.dependencies import CurrentUser
from app.modules.maintenance.repository import MaintenanceRepository
from app.modules.maintenance.schemas import (
    MaintenancePreview,
    MaintenanceRequest,
)
from app.modules.maintenance.service import MaintenanceService
from app.modules.notifications.service import NotificationService, get_notification_service
from app.modules.resources.router import PROBLEM_RESPONSES, ResourceId

router = APIRouter(tags=["Mentenanță"])

MaintenanceId = Annotated[int, Path(ge=1, description="Identificatorul blocării.")]

RESPONSES = {
    **PROBLEM_RESPONSES,
    status.HTTP_422_UNPROCESSABLE_CONTENT: PROBLEM_RESPONSES[status.HTTP_409_CONFLICT]
    | {"description": "Începutul în trecut sau o sesiune în desfășurare fără opțiune."},
}


def get_maintenance_service(
    session: Annotated[Session, Depends(get_session)],
    notifications: Annotated[NotificationService, Depends(get_notification_service)],
    user: CurrentUser,
) -> MaintenanceService:
    """Serviciul de mentenanță pentru utilizatorul autentificat (fără token valid: 401)."""
    return MaintenanceService(MaintenanceRepository(session), notifications, user.id)


Service = Annotated[MaintenanceService, Depends(get_maintenance_service)]


@router.post("/resources/{resource_id}/maintenance/preview", responses=RESPONSES)
def preview_maintenance(
    resource_id: ResourceId, body: MaintenanceRequest, service: Service
) -> MaintenancePreview:
    """Rezervările și cererile pe care blocarea le-ar anula, fără să salveze nimic.

    Coduri: 400 (sfârșitul înaintea începutului), 422 `INTERVAL_IN_PAST`, 409
    `MAINTENANCE_OVERLAP` (cu `existingMaintenance`). Rol: administratorul resursei.
    """
    return service.preview(resource_id, body)
