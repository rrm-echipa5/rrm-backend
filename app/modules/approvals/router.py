from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.approvals.repository import ApprovalRepository, ApprovalRequestFilter
from app.modules.approvals.schemas import ApprovalRequestOut, ApprovalRequestPage
from app.modules.approvals.service import ApprovalService
from app.modules.auth.dependencies import CurrentUser
from app.modules.reservations.schemas import ApprovalStage
from app.modules.resources.router import PROBLEM_RESPONSES

router = APIRouter(tags=["Aprobări"])

ReservationId = Annotated[int, Path(ge=1, description="Identificatorul rezervării.")]


def get_approval_service(
    session: Annotated[Session, Depends(get_session)],
    user: CurrentUser,
) -> ApprovalService:
    """Serviciul de aprobări pentru utilizatorul autentificat (fără token valid: 401)."""
    return ApprovalService(ApprovalRepository(session), user.id)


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
