"""Endpoint-urile certificărilor unei resurse (KAN-93, tag-ul Resurse din `rrm-api.yaml`)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.auth.dependencies import CurrentUser
from app.modules.certifications.repository import CertificationFilter, CertificationRepository
from app.modules.certifications.schemas import (
    CertificationGrantRequest,
    CertificationPage,
    CertificationUpdateRequest,
    RevokeCertificationRequest,
)
from app.modules.certifications.service import CertificationService
from app.modules.notifications.service import NotificationService, get_notification_service
from app.modules.resources.router import PROBLEM_RESPONSES, ResourceId
from app.modules.resources.schemas import CertificationOut, CertificationStatus

router = APIRouter(tags=["Resurse"])

CertificationId = Annotated[int, Path(ge=1, description="Identificatorul certificării.")]

RESPONSES = {
    **PROBLEM_RESPONSES,
    status.HTTP_422_UNPROCESSABLE_CONTENT: PROBLEM_RESPONSES[status.HTTP_409_CONFLICT]
    | {"description": "Utilizatorul nu există sau data de expirare e în trecut."},
}


def get_certification_service(
    session: Annotated[Session, Depends(get_session)],
    notifications: Annotated[NotificationService, Depends(get_notification_service)],
    user: CurrentUser,
) -> CertificationService:
    """Serviciul de certificări pentru utilizatorul autentificat (fără token valid: 401)."""
    return CertificationService(CertificationRepository(session), notifications, user.id)


Service = Annotated[CertificationService, Depends(get_certification_service)]


@router.get("/resources/{resource_id}/certifications", responses=RESPONSES)
def list_resource_certifications(  # noqa: PLR0913 - parametrii de filtrare din rrm-api.yaml
    resource_id: ResourceId,
    service: Service,
    statuses: Annotated[list[CertificationStatus] | None, Query(alias="status")] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    sort: Annotated[
        str, Query(pattern=r"^(userName|level|grantedAt|expiresAt)(,(asc|desc))?$")
    ] = "userName,asc",
) -> CertificationPage:
    """Utilizatorii certificați pentru resursă, cu nivelul, data expirării și starea.

    Roluri: administratorul resursei, `SYSTEM_ADMIN`.
    """
    sort_field, _, direction = sort.partition(",")
    certification_filter = CertificationFilter(
        resource_id=resource_id,
        statuses=tuple(dict.fromkeys(statuses or ())),
        query=q.strip() if q and q.strip() else None,
        sort_field=sort_field,
        descending=direction == "desc",
    )
    return service.list_certifications(certification_filter, page, size)


@router.post(
    "/resources/{resource_id}/certifications",
    status_code=status.HTTP_201_CREATED,
    responses=RESPONSES,
)
def grant_certification(
    resource_id: ResourceId,
    body: CertificationGrantRequest,
    service: Service,
    request: Request,
    response: Response,
) -> CertificationOut:
    """Certifică un utilizator, cu un nivel și, opțional, o dată de expirare.

    Coduri: 409 `CERTIFICATION_EXISTS` (are deja o certificare nerevocată), 422
    `USER_NOT_FOUND`, 422 `INTERVAL_IN_PAST`. Roluri: administratorul resursei, `SYSTEM_ADMIN`.
    """
    certification = service.grant(resource_id, body)
    response.headers["Location"] = str(
        request.url_for(
            "update_certification", resource_id=resource_id, certification_id=certification.id
        )
    )
    return certification


@router.put("/resources/{resource_id}/certifications/{certification_id}", responses=RESPONSES)
def update_certification(
    resource_id: ResourceId,
    certification_id: CertificationId,
    body: CertificationUpdateRequest,
    service: Service,
) -> CertificationOut:
    """Schimbă nivelul sau data de expirare; o certificare `REVOKED` întoarce 409."""
    return service.update(resource_id, certification_id, body)


@router.post(
    "/resources/{resource_id}/certifications/{certification_id}/revoke",
    responses=RESPONSES,
)
def revoke_certification(
    resource_id: ResourceId,
    certification_id: CertificationId,
    body: RevokeCertificationRequest,
    service: Service,
) -> CertificationOut:
    """Retrage certificarea, cu motiv; utilizatorul este notificat.

    O certificare deja retrasă întoarce 409. Roluri: administratorul resursei, `SYSTEM_ADMIN`.
    """
    return service.revoke(resource_id, certification_id, body.reason)
