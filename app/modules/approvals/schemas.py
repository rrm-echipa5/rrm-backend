"""Schemele JSON ale aprobărilor, cu aceleași nume ca în `rrm-api.yaml`."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import StringConstraints

from app.modules.reservations.schemas import ApprovalOut, ApprovalStage, ResourceRef
from app.modules.resources.schemas import ApiModel, ApprovalFlow, PageMeta, UserRef
from app.modules.users.schemas import ProjectBudgetOut


class BlockingCode(StrEnum):
    """Codurile `422` pe care le-ar întoarce aprobarea, în ordinea verificărilor."""

    RESOURCE_NOT_ACTIVE = "RESOURCE_NOT_ACTIVE"
    CERTIFICATION_MISSING = "CERTIFICATION_MISSING"
    NOT_PROJECT_MEMBER = "NOT_PROJECT_MEMBER"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"


class PendingStatus(StrEnum):
    """Valorile `ReservationStatus` care înseamnă „în așteptare”."""

    PENDING = "PENDING"
    PENDING_ADMIN = "PENDING_ADMIN"


class ApprovalChecks(ApiModel):
    """Verificările automate ale unei cereri (`ApprovalChecks`)."""

    resource_active: bool
    certification_valid: bool
    required_certification_level: int | None
    requester_certification_level: int | None
    project_member: bool
    budget_sufficient: bool
    remaining_hours: float
    can_approve: bool
    blocking_codes: list[BlockingCode]


class ApprovalRequestOut(ApiModel):
    """O cerere care așteaptă decizia utilizatorului curent (`ApprovalRequest`)."""

    reservation_id: int
    resource: ResourceRef
    requester: UserRef
    project: ProjectBudgetOut
    start: datetime
    end: datetime
    hours: float
    purpose: str
    status: PendingStatus
    approval_flow: ApprovalFlow
    stage: ApprovalStage
    created_at: datetime
    previous_approvals: list[ApprovalOut]
    checks: ApprovalChecks


class ApprovalRequestPage(ApiModel):
    """O pagină de cereri în așteptare (`ApprovalRequestPage`)."""

    content: list[ApprovalRequestOut]
    page: PageMeta


class ApproveReservationRequest(ApiModel):
    """Corpul opțional al aprobării (`ApproveReservationRequest`)."""

    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class RejectReservationRequest(ApiModel):
    """Corpul respingerii (`RejectReservationRequest`); motivul este obligatoriu."""

    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]
