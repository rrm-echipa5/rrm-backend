from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.orm import Session

from app.core.errors import PROBLEM_MEDIA_TYPE, Problem
from app.db.session import get_session
from app.modules.approvals.repository import ApprovalRepository, ApprovalRequestFilter
from app.modules.approvals.schemas import (
    ApprovalRequestOut,
    ApprovalRequestPage,
    ApproveReservationRequest,
    RejectReservationRequest,
)
from app.modules.approvals.service import ApprovalService
from app.modules.auth.dependencies import CurrentUser
from app.modules.notifications.service import NotificationService, get_notification_service
from app.modules.reservations.schemas import ApprovalStage, ReservationOut
from app.modules.resources.router import PROBLEM_RESPONSES

router = APIRouter(tags=["Aprobări"])

ReservationId = Annotated[int, Path(ge=1, description="Identificatorul rezervării.")]


def get_approval_service(
    session: Annotated[Session, Depends(get_session)],
    user: CurrentUser,
    notifications: Annotated[NotificationService, Depends(get_notification_service)],
) -> ApprovalService:
    """Serviciul de aprobări pentru utilizatorul autentificat (fără token valid: 401)."""
    return ApprovalService(ApprovalRepository(session), user.id, notifications)


Service = Annotated[ApprovalService, Depends(get_approval_service)]


@router.get("/approval-requests", responses=PROBLEM_RESPONSES)
def list_approval_requests(
    service: Service,
    stage: Annotated[ApprovalStage | None, Query()] = None,
    resource_id: Annotated[int | None, Query(alias="resourceId", ge=1)] = None,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    sort: Annotated[
        str, Query(pattern=r"^(id|start|end|status|createdAt)(,(asc|desc))?$")
    ] = "start,asc",
) -> ApprovalRequestPage:
    """Cererile care așteaptă decizia utilizatorului curent, cu verificările automate.

    Coordonatorul echipei vede cererile `PENDING`, administratorul resursei pe cele
    `PENDING_ADMIN`. Roluri: `RESEARCHER` (coordonator), `RESOURCE_ADMIN`.
    """
    sort_field, _, direction = sort.partition(",")
    request_filter = ApprovalRequestFilter(
        approver_id=service.current_user_id,
        stage=stage,
        resource_id=resource_id,
        sort_field=sort_field,
        descending=direction == "desc",
    )
    return service.list_requests(request_filter, page, size)


@router.get("/approval-requests/{reservation_id}", responses=PROBLEM_RESPONSES)
def get_approval_request(reservation_id: ReservationId, service: Service) -> ApprovalRequestOut:
    """O cerere în așteptare, cu verificările automate refăcute acum.

    O cerere care nu mai așteaptă decizia dă 409 `INVALID_STATE`. Roluri: aprobatorul etapei
    curente (coordonatorul echipei pentru `PENDING`, administratorul resursei pentru
    `PENDING_ADMIN`).
    """
    return service.get_request(reservation_id)


APPROVE_RESPONSES: dict[int | str, dict[str, object]] = PROBLEM_RESPONSES | {
    status.HTTP_422_UNPROCESSABLE_CONTENT: {
        "model": Problem,
        "content": {PROBLEM_MEDIA_TYPE: {}},
        "description": (
            "O verificare automată eșuează: `RESOURCE_NOT_ACTIVE`, `CERTIFICATION_MISSING`, "
            "`NOT_PROJECT_MEMBER` sau `BUDGET_EXCEEDED`."
        ),
    },
}


@router.post("/reservations/{reservation_id}/approve", responses=APPROVE_RESPONSES)
def approve_reservation(
    reservation_id: ReservationId,
    service: Service,
    body: ApproveReservationRequest | None = None,
) -> ReservationOut:
    """Aprobă etapa curentă a cererii, după ce verificările automate se refac.

    Rezervarea devine `CONFIRMED` (fluxul `COORDINATOR` sau avizul administratorului) ori
    `PENDING_ADMIN` (decizia coordonatorului în fluxul `COORDINATOR_AND_ADMIN`). O cerere anulată
    sau deja decisă dă 409 `INVALID_STATE`. Roluri: aprobatorul etapei curente.
    """
    return service.approve(reservation_id, body.comment if body else None)


@router.post("/reservations/{reservation_id}/reject", responses=PROBLEM_RESPONSES)
def reject_reservation(
    reservation_id: ReservationId, body: RejectReservationRequest, service: Service
) -> ReservationOut:
    """Respinge cererea, cu motiv obligatoriu; statusul devine `REJECTED`.

    Intervalul se eliberează, iar studentul primește motivul. O cerere anulată sau deja decisă
    dă 409 `INVALID_STATE`. Roluri: aprobatorul etapei curente.
    """
    return service.reject(reservation_id, body.reason)
