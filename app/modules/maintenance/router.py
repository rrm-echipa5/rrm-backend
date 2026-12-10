"""Endpoint-urile de mentenanță (KAN-95, KAN-96, KAN-97; tag-ul Mentenanță din `rrm-api.yaml`)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from pydantic import AwareDatetime
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.auth.dependencies import CurrentUser
from app.modules.maintenance.repository import MaintenanceFilter, MaintenanceRepository
from app.modules.maintenance.schemas import (
    MaintenanceBlockOut,
    MaintenanceBlockPage,
    MaintenancePreview,
    MaintenanceRequest,
    MaintenanceResult,
    MaintenanceStatus,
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


@router.get("/resources/{resource_id}/maintenance", responses=RESPONSES)
def list_maintenance(  # noqa: PLR0913 - parametrii de filtrare din rrm-api.yaml
    resource_id: ResourceId,
    service: Service,
    statuses: Annotated[list[MaintenanceStatus] | None, Query(alias="status")] = None,
    start: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    end: Annotated[AwareDatetime | None, Query(alias="to")] = None,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    sort: Annotated[str, Query(pattern=r"^(start|createdAt)(,(asc|desc))?$")] = "start,desc",
) -> MaintenanceBlockPage:
    """Istoricul blocărilor resursei, implicit de la cea mai recentă.

    Orice utilizator autentificat; motivul și numărul de rezervări anulate doar pentru
    administratorul resursei și `SYSTEM_ADMIN`.
    """
    sort_field, _, direction = sort.partition(",")
    maintenance_filter = MaintenanceFilter(
        resource_id=resource_id,
        statuses=tuple(dict.fromkeys(statuses or ())),
        start=start,
        end=end,
        sort_field=sort_field,
        descending=direction != "asc",
    )
    return service.list_blocks(maintenance_filter, page, size)


@router.post(
    "/resources/{resource_id}/maintenance",
    status_code=status.HTTP_201_CREATED,
    responses=RESPONSES,
)
def create_maintenance(
    resource_id: ResourceId,
    body: MaintenanceRequest,
    service: Service,
    request: Request,
    response: Response,
) -> MaintenanceResult:
    """Blochează resursa și anulează rezervările din interval; cei afectați sunt notificați.

    O sesiune în desfășurare cere `inProgressHandling`, altfel 422 `SESSION_IN_PROGRESS`.
    Rol: administratorul resursei.
    """
    result = service.create(resource_id, body)
    response.headers["Location"] = str(
        request.url_for(
            "get_maintenance", resource_id=resource_id, maintenance_id=result.maintenance.id
        )
    )
    return result


@router.get("/resources/{resource_id}/maintenance/{maintenance_id}", responses=RESPONSES)
def get_maintenance(
    resource_id: ResourceId, maintenance_id: MaintenanceId, service: Service
) -> MaintenanceResult:
    """Blocarea, cu rezervările anulate. Roluri: administratorul resursei, `SYSTEM_ADMIN`."""
    return service.get(resource_id, maintenance_id)


@router.put("/resources/{resource_id}/maintenance/{maintenance_id}", responses=RESPONSES)
def update_maintenance(
    resource_id: ResourceId,
    maintenance_id: MaintenanceId,
    body: MaintenanceRequest,
    service: Service,
) -> MaintenanceResult:
    """Modifică o blocare programată sau în curs; una încheiată sau anulată întoarce 409.

    Rol: administratorul resursei.
    """
    return service.update(resource_id, maintenance_id, body)


@router.post("/resources/{resource_id}/maintenance/{maintenance_id}/end", responses=RESPONSES)
def end_maintenance(
    resource_id: ResourceId, maintenance_id: MaintenanceId, service: Service
) -> MaintenanceBlockOut:
    """Încheie acum o blocare în curs (și reactivează o resursă defectă).

    Rol: administratorul resursei.
    """
    return service.end(resource_id, maintenance_id)


@router.post("/resources/{resource_id}/maintenance/{maintenance_id}/cancel", responses=RESPONSES)
def cancel_maintenance(
    resource_id: ResourceId, maintenance_id: MaintenanceId, service: Service
) -> MaintenanceBlockOut:
    """Anulează o blocare programată. Rol: administratorul resursei."""
    return service.cancel(resource_id, maintenance_id)
