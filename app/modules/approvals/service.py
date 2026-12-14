import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.core.errors import BusinessRuleError, ConflictError, ForbiddenError, NotFoundError
from app.modules.approvals.repository import ApprovalRepository, ApprovalRequestFilter
from app.modules.approvals.schemas import (
    ApprovalChecks,
    ApprovalRequestOut,
    ApprovalRequestPage,
    BlockingCode,
    PendingStatus,
)
from app.modules.notifications.models import NotificationType
from app.modules.notifications.service import NotificationService
from app.modules.reservations.models import Approval, Reservation, ReservationStatus
from app.modules.reservations.schemas import (
    ApprovalOut,
    ApprovalStage,
    Decision,
    ReservationOut,
    ResourceRef,
)
from app.modules.reservations.service import LOCAL_TIMEZONE, format_hours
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

# Mesajele erorilor 422 ale aprobării, după codul primei verificări care eșuează.
BLOCKING_MESSAGES = {
    BlockingCode.RESOURCE_NOT_ACTIVE: "Resursa nu este activă; cererea poate fi doar respinsă.",
    BlockingCode.CERTIFICATION_MISSING: (
        "Solicitantul nu mai are certificarea cerută de resursă, valabilă până la sfârșitul "
        "rezervării."
    ),
    BlockingCode.NOT_PROJECT_MEMBER: "Solicitantul nu mai este membru al echipei proiectului.",
    BlockingCode.BUDGET_EXCEEDED: "Bugetul de ore al proiectului nu mai acoperă rezervarea.",
}


def _interval(reservation: Reservation) -> str:
    """Intervalul rezervării în ora României, ca în mesaje: `11.11.2026, 14:00-15:30`."""
    start = reservation.start_at.astimezone(LOCAL_TIMEZONE)
    end = reservation.end_at.astimezone(LOCAL_TIMEZONE)
    return f"{start:%d.%m.%Y, %H:%M}-{end:%H:%M}"


class ApprovalService:
    """Cererile în așteptare și verificările automate ale aprobării (KAN-103).

    Fiecare cerere o vede doar aprobatorul etapei curente: coordonatorul echipei proiectului
    pentru `PENDING`, administratorul resursei pentru `PENDING_ADMIN`.

    Args:
        repository: Accesul la rezervări și la datele verificărilor.
        current_user_id: Id-ul utilizatorului care face cererea.
    """

    def __init__(
        self,
        repository: ApprovalRepository,
        current_user_id: int,
        notifications: NotificationService | None = None,
    ) -> None:
        self._repository = repository
        self._current_user_id = current_user_id
        self._notifications = notifications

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
        self._current_stage(reservation)
        return self._to_out(reservation)

    def approve(self, reservation_id: int, comment: str | None) -> ReservationOut:
        """Aprobă etapa curentă a cererii (KAN-104, cazul de utilizare 2.2).

        Rândul rezervării rămâne blocat până la commit, ca decizia să nu se suprapună cu o anulare
        sau cu altă decizie; rândul proiectului, ca două aprobări din același proiect să nu treacă
        amândouă de verificarea bugetului. O cerere al cărei interval a început nu se mai poate
        aproba (422 `INTERVAL_IN_PAST`, KAN-243). Verificările automate se refac; prima care
        eșuează dă 422 cu codul ei, iar la buget depășit coordonatorul este notificat. Fluxul se
        citește din cerere: etapa coordonatorului din `COORDINATOR_AND_ADMIN` trece cererea în
        `PENDING_ADMIN` (administratorul resursei este notificat), altfel ea devine `CONFIRMED`
        (studentul este notificat).
        """
        reservation = self._locked(reservation_id)
        stage = self._current_stage(reservation)
        if reservation.start_at <= datetime.now(UTC):
            raise BusinessRuleError(
                "INTERVAL_IN_PAST",
                "Intervalul cererii a început deja; cererea poate fi doar respinsă.",
            )
        self._repository.lock_project(reservation.project_id)
        blocking = self.checks(reservation).blocking_codes
        if blocking:
            code = blocking[0]
            if code == BlockingCode.BUDGET_EXCEEDED:
                self._notify_budget_exceeded(reservation)
            raise BusinessRuleError(code, BLOCKING_MESSAGES[code])
        approver_name = self._current_user_name()
        reservation.approvals.append(
            Approval(
                stage=stage,
                decision=Decision.APPROVED,
                approver_id=self._current_user_id,
                decided_at=datetime.now(UTC),
                comment=comment or None,
            )
        )
        needs_admin = (
            stage == ApprovalStage.COORDINATOR
            and reservation.approval_flow == ApprovalFlow.COORDINATOR_AND_ADMIN
        )
        if needs_admin:
            reservation.status = ReservationStatus.PENDING_ADMIN
            self._notify(
                reservation.resource.administrator_id,
                NotificationType.APPROVAL_REQUIRED,
                f"Cerere de avizat: {reservation.resource.name}",
                f"{approver_name} a aprobat cererea lui {reservation.requester.name} pentru "
                f"{reservation.resource.name} pe {_interval(reservation)}, pentru proiectul "
                f"{reservation.project.title}. Cererea așteaptă avizul tău.",
                reservation,
            )
        else:
            reservation.status = ReservationStatus.CONFIRMED
            body = (
                f"Rezervarea pentru {reservation.resource.name} pe {_interval(reservation)} a "
                f"fost confirmată de {approver_name}."
            )
            if comment:
                body += f" Comentariu: {comment}"
            self._notify(
                reservation.requester_id,
                NotificationType.RESERVATION_CONFIRMED,
                f"Rezervare confirmată: {reservation.resource.name}",
                body,
                reservation,
            )
        self._repository.commit_and_refresh(reservation)
        return ReservationOut.model_validate(reservation)

    def reject(self, reservation_id: int, reason: str) -> ReservationOut:
        """Respinge cererea, cu motiv (KAN-104): statusul devine `REJECTED`.

        Intervalul se eliberează singur (constrângerea de suprapunere ia în calcul doar
        cererile active), iar studentul este notificat, cu motivul. Respingerea nu depinde de
        verificările automate.
        """
        reservation = self._locked(reservation_id)
        stage = self._current_stage(reservation)
        approver_name = self._current_user_name()
        reservation.approvals.append(
            Approval(
                stage=stage,
                decision=Decision.REJECTED,
                approver_id=self._current_user_id,
                decided_at=datetime.now(UTC),
                comment=reason,
            )
        )
        reservation.status = ReservationStatus.REJECTED
        self._notify(
            reservation.requester_id,
            NotificationType.RESERVATION_REJECTED,
            f"Cerere respinsă: {reservation.resource.name}",
            f"Cererea pentru {reservation.resource.name} pe {_interval(reservation)} a fost "
            f"respinsă de {approver_name}. Motiv: {reason}",
            reservation,
        )
        self._repository.commit_and_refresh(reservation)
        return ReservationOut.model_validate(reservation)

    def _locked(self, reservation_id: int) -> Reservation:
        reservation = self._repository.find_by_id_for_update(reservation_id)
        if reservation is None:
            raise NotFoundError(f"Rezervarea {reservation_id} nu există.")
        return reservation

    def _current_stage(self, reservation: Reservation) -> ApprovalStage:
        """Etapa care așteaptă decizia, dacă utilizatorul curent o decide.

        409 `INVALID_STATE` pentru un aprobator al cererii dacă ea nu mai este în așteptare;
        403 pentru cine nu este aprobatorul etapei curente.
        """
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
        return stage

    def _notify_budget_exceeded(self, reservation: Reservation) -> None:
        """Anunță coordonatorul că bugetul nu mai acoperă cererea (aprobarea primește 422).

        Decizia nu se salvează: tranzacția ei se anulează (eliberând rândul blocat), iar
        notificarea se salvează separat. Coordonatorul care aprobă el însuși vede deja eroarea.
        Un răspuns de eroare nu rulează sarcinile de fundal, așa că e-mailul îl trimite jobul
        de reîncercare, la următoarea rulare.
        """
        coordinator_id = reservation.project.team.coordinator_id
        if self._notifications is None or coordinator_id == self._current_user_id:
            return
        reservation_id = reservation.id
        title = f"Buget depășit: {reservation.project.title}"
        body = (
            f"Cererea lui {reservation.requester.name} pentru {reservation.resource.name} pe "
            f"{_interval(reservation)} nu poate fi aprobată: bugetul proiectului "
            f"{reservation.project.title} nu mai acoperă cele {format_hours(reservation.hours)}."
        )
        self._repository.rollback()
        self._notifications.notify(
            coordinator_id,
            NotificationType.BUDGET_EXCEEDED,
            title,
            body,
            reservation_id=reservation_id,
            email=True,
        )
        self._repository.commit()

    def _notify(
        self,
        recipient_id: int,
        notification_type: NotificationType,
        title: str,
        body: str,
        reservation: Reservation,
    ) -> None:
        if self._notifications is not None:
            self._notifications.notify(
                recipient_id,
                notification_type,
                title,
                body,
                reservation_id=reservation.id,
                email=True,
            )

    def _current_user_name(self) -> str:
        user = self._repository.find_user(self._current_user_id)
        return user.name if user is not None else f"Utilizatorul {self._current_user_id}"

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
