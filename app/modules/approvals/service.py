import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.modules.approvals.repository import ApprovalRepository, ApprovalRequestFilter
from app.modules.approvals.schemas import (
    ApprovalChecks,
    ApprovalRequestOut,
    ApprovalRequestPage,
    BlockingCode,
    PendingStatus,
)
from app.modules.reservations.models import Reservation, ReservationStatus
from app.modules.reservations.schemas import ApprovalOut, ApprovalStage, ResourceRef
from app.modules.reservations.service import LOCAL_TIMEZONE
from app.modules.resources.schemas import ApprovalFlow, PageMeta, ResourceStatus, UserRef
from app.modules.teams.service import project_budget
from app.modules.users.models import Role
from app.modules.users.schemas import TeamRef

# Rolurile care pot avea cereri de aprobat: coordonatorii (cercetători) și administratorii.
APPROVER_ROLES = frozenset({Role.RESEARCHER, Role.RESOURCE_ADMIN})

# Etapa care așteaptă decizia, după statusul cererii.
STAGE_BY_STATUS = {
    ReservationStatus.PENDING: ApprovalStage.COORDINATOR,
    ReservationStatus.PENDING_ADMIN: ApprovalStage.RESOURCE_ADMIN,
}


class ApprovalService:
    """Cererile în așteptare și verificările automate ale aprobării (KAN-103).

    Fiecare cerere o vede doar aprobatorul etapei curente: coordonatorul echipei proiectului
    pentru `PENDING`, administratorul resursei pentru `PENDING_ADMIN`.

    Args:
        repository: Accesul la rezervări și la datele verificărilor.
        current_user_id: Id-ul utilizatorului care face cererea.
    """

    def __init__(self, repository: ApprovalRepository, current_user_id: int) -> None:
        self._repository = repository
        self._current_user_id = current_user_id

    @property
    def current_user_id(self) -> int:
        """Id-ul utilizatorului în numele căruia se face cererea."""
        return self._current_user_id

    def list_requests(
        self, request_filter: ApprovalRequestFilter, page: int, size: int
    ) -> ApprovalRequestPage:
        """Întoarce o pagină din cererile care așteaptă decizia utilizatorului curent."""
        user = self._repository.find_user(self._current_user_id)
        if user is None or user.role not in APPROVER_ROLES:
            raise ForbiddenError("Doar coordonatorii și administratorii de resurse aprobă cereri.")
        items, total = self._repository.find_pending_page(request_filter, page, size)
        return ApprovalRequestPage(
            content=[self._to_out(item) for item in items],
            page=PageMeta(
                page=page,
                size=size,
                total_elements=total,
                total_pages=math.ceil(total / size),
            ),
        )

    def get_request(self, reservation_id: int) -> ApprovalRequestOut:
        """Întoarce cererea, cu verificările refăcute acum.

        404 dacă nu există; 409 `INVALID_STATE` pentru un aprobator al cererii dacă ea nu mai
        este în așteptare; 403 pentru cine nu este aprobatorul etapei curente.
        """
        reservation = self._repository.find_by_id(reservation_id)
        if reservation is None:
            raise NotFoundError(f"Rezervarea {reservation_id} nu există.")
        stage = STAGE_BY_STATUS.get(ReservationStatus(reservation.status))
        if stage is None:
            if self._is_coordinator(reservation) or self._is_resource_admin(reservation):
                raise ConflictError(
                    "INVALID_STATE",
                    f"Cererea are statusul {reservation.status} și nu mai așteaptă o decizie.",
                )
            raise ForbiddenError("Nu ești aprobatorul acestei cereri.")
        if not self.is_stage_approver(reservation, stage):
            raise ForbiddenError("Nu ești aprobatorul etapei curente a acestei cereri.")
        return self._to_out(reservation)

    def is_stage_approver(self, reservation: Reservation, stage: ApprovalStage) -> bool:
        """Dacă utilizatorul curent decide etapa dată a cererii."""
        if stage == ApprovalStage.COORDINATOR:
            return self._is_coordinator(reservation)
        return self._is_resource_admin(reservation)

    def checks(self, reservation: Reservation) -> ApprovalChecks:
        """Verificările automate ale cererii, calculate acum (refolosite la aprobare)."""
        return self._checks(reservation, self._repository.remaining_hours(reservation.project_id))

    def _checks(self, reservation: Reservation, remaining_hours: Decimal) -> ApprovalChecks:
        resource = reservation.resource
        rule = resource.usage_rule
        required = rule.required_certification_level if rule is not None else None
        last_moment = max(reservation.end_at - timedelta(microseconds=1), datetime.now(UTC))
        valid_on = last_moment.astimezone(LOCAL_TIMEZONE).date()
        level = self._repository.certification_level(
            reservation.requester_id, resource.id, valid_on
        )
        resource_active = resource.status == ResourceStatus.ACTIVE
        certification_valid = required is None or (level is not None and level >= required)
        project_member = self._repository.is_team_member(
            reservation.project.team_id, reservation.requester_id
        )
        budget_sufficient = reservation.hours <= remaining_hours
        blocking = [
            code
            for code, passed in (
                (BlockingCode.RESOURCE_NOT_ACTIVE, resource_active),
                (BlockingCode.CERTIFICATION_MISSING, certification_valid),
                (BlockingCode.NOT_PROJECT_MEMBER, project_member),
                (BlockingCode.BUDGET_EXCEEDED, budget_sufficient),
            )
            if not passed
        ]
        return ApprovalChecks(
            resource_active=resource_active,
            certification_valid=certification_valid,
            required_certification_level=required,
            requester_certification_level=level,
            project_member=project_member,
            budget_sufficient=budget_sufficient,
            remaining_hours=float(remaining_hours),
            can_approve=not blocking,
            blocking_codes=blocking,
        )

    def _is_coordinator(self, reservation: Reservation) -> bool:
        return reservation.project.team.coordinator_id == self._current_user_id

    def _is_resource_admin(self, reservation: Reservation) -> bool:
        return reservation.resource.administrator_id == self._current_user_id

    def _to_out(self, reservation: Reservation) -> ApprovalRequestOut:
        status = PendingStatus(reservation.status)
        budget = self._repository.project_budget(reservation.project_id)
        assert budget is not None  # noqa: S101 - cheie străină
        team = reservation.project.team
        coordinator = self._repository.find_user(team.coordinator_id)
        assert coordinator is not None  # noqa: S101 - cheie străină
        team_ref = TeamRef(
            id=team.id, name=team.name, coordinator=UserRef.model_validate(coordinator)
        )
        return ApprovalRequestOut(
            reservation_id=reservation.id,
            resource=ResourceRef.model_validate(reservation.resource),
            requester=UserRef.model_validate(reservation.requester),
            project=project_budget(budget, team_ref),
            start=reservation.start_at,
            end=reservation.end_at,
            hours=float(reservation.hours),
            purpose=reservation.purpose,
            status=status,
            approval_flow=ApprovalFlow(reservation.approval_flow),
            stage=STAGE_BY_STATUS[ReservationStatus(status)],
            created_at=reservation.created_at,
            previous_approvals=[
                ApprovalOut.model_validate(approval) for approval in reservation.approvals
            ],
            checks=self._checks(reservation, budget["remaining_hours"]),
        )
