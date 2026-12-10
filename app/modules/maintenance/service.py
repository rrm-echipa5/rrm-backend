"""Blocarea resurselor pentru mentenanță (cazul de utilizare 2.3, diagrama de secvențe 6.3)."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus

from app.core.errors import (
    ApiError,
    BusinessRuleError,
    FieldError,
    ForbiddenError,
    NotFoundError,
    ValidationFailedError,
)
from app.modules.maintenance.models import MaintenanceBlock
from app.modules.maintenance.repository import (
    CANCELLABLE_STATUSES,
    MaintenanceRepository,
)
from app.modules.maintenance.schemas import (
    AffectedReservation,
    MaintenanceBlockOut,
    MaintenancePreview,
    MaintenanceRequest,
    MaintenanceStatus,
    WorkType,
)
from app.modules.notifications.service import NotificationService
from app.modules.reservations.models import Reservation
from app.modules.reservations.schemas import ProjectRef
from app.modules.resources.models import Resource
from app.modules.resources.schemas import ResourceRef, UserRef

# O blocare care începe „acum” ajunge la server cu câteva secunde întârziere; până la 5 minute
# în urmă, începutul nu e considerat în trecut, iar blocarea pornește imediat (`ACTIVE`).
START_NOW_TOLERANCE = timedelta(minutes=5)


class MaintenanceOverlapError(ApiError):
    """Intervalul se suprapune cu o blocare programată sau în curs (409 `MAINTENANCE_OVERLAP`)."""

    def __init__(self, existing: MaintenanceBlockOut) -> None:
        super().__init__(
            HTTPStatus.CONFLICT,
            "MAINTENANCE_OVERLAP",
            "Intervalul se suprapune cu o mentenanță deja programată; o poți extinde pe aceea.",
            extra={"existingMaintenance": existing.model_dump(mode="json", by_alias=True)},
        )


@dataclass
class _Affected:
    """Rezervările din interval: cele de anulat și sesiunea în desfășurare, dacă există."""

    reservations: Sequence[Reservation]
    in_progress: Reservation | None


class MaintenanceService:
    """Regulile mentenanței, după `rrm-api.yaml`.

    Previzualizarea, blocarea și modificările le face doar administratorul resursei; o blocare
    o vede și `SYSTEM_ADMIN`, iar istoricul îl vede oricine, fără motiv și fără numărul de
    rezervări anulate.

    Args:
        repository: Accesul la blocări, resurse și rezervări.
        notifications: Serviciul de notificări (KAN-112), în tranzacția cererii.
        current_user_id: Id-ul utilizatorului care face cererea.
    """

    def __init__(
        self,
        repository: MaintenanceRepository,
        notifications: NotificationService,
        current_user_id: int,
    ) -> None:
        self._repository = repository
        self._notifications = notifications
        self._current_user_id = current_user_id

    # --- KAN-95: previzualizarea -------------------------------------------------------------

    def preview(self, resource_id: int, request: MaintenanceRequest) -> MaintenancePreview:
        """Validează intervalul și întoarce, fără să salveze nimic, rezervările afectate."""
        resource = self._get_resource_to_manage(resource_id)
        now = datetime.now(UTC)
        self._validate_interval(request.start, request.end, now)
        self._check_overlap(resource, request.start, request.end)
        affected = self._affected(resource.id, request.start, request.end)
        cancelled = [self._to_affected(reservation) for reservation in affected.reservations]
        return MaintenancePreview(
            resource=ResourceRef.model_validate(resource),
            work_type=request.work_type,
            start=request.start,
            end=request.end,
            affected_reservations=cancelled,
            in_progress_reservation=(
                self._to_affected(affected.in_progress) if affected.in_progress else None
            ),
            total_hours_returned=sum(item.hours_returned for item in cancelled),
        )

    # --- Verificări --------------------------------------------------------------------------

    def _affected(self, resource_id: int, start: datetime, end: datetime | None) -> _Affected:
        reservations = self._repository.find_active_reservations(
            resource_id, start, end, CANCELLABLE_STATUSES
        )
        in_progress = self._repository.find_active_reservations(
            resource_id, start, end, ("IN_PROGRESS",)
        )
        return _Affected(reservations, in_progress[0] if in_progress else None)

    def _validate_interval(self, start: datetime, end: datetime | None, now: datetime) -> None:
        if end is not None and end <= start:
            self._end_before_start()
        if start < now - START_NOW_TOLERANCE:
            raise BusinessRuleError(
                "INTERVAL_IN_PAST", "Începutul mentenanței nu poate fi în trecut."
            )

    @staticmethod
    def _end_before_start(message: str = "Sfârșitul trebuie să fie după început.") -> None:
        raise ValidationFailedError([FieldError(field="end", message=message)])

    def _check_overlap(
        self,
        resource: Resource,
        start: datetime,
        end: datetime | None,
        exclude_id: int | None = None,
    ) -> None:
        existing = self._repository.find_overlapping_block(resource.id, start, end, exclude_id)
        if existing is not None:
            raise MaintenanceOverlapError(self._to_out(existing, resource, full=True))

    def _get_resource_to_manage(self, resource_id: int, *, for_update: bool = False) -> Resource:
        resource = self._repository.find_resource(resource_id, for_update=for_update)
        if resource is None:
            raise NotFoundError(f"Resursa {resource_id} nu există.")
        if resource.administrator_id != self._current_user_id:
            raise ForbiddenError("Doar administratorul resursei o poate bloca pentru mentenanță.")
        return resource

    def _to_affected(self, reservation: Reservation) -> AffectedReservation:
        """Rezervarea afectată, în forma din API; orele revin doar pentru cele confirmate."""
        coordinator = self._repository.find_user(reservation.project.team.coordinator_id)
        return AffectedReservation(
            id=reservation.id,
            requester=UserRef(id=reservation.requester.id, name=reservation.requester.name),
            coordinator=(
                UserRef(id=coordinator.id, name=coordinator.name) if coordinator else None
            ),
            project=ProjectRef(id=reservation.project.id, title=reservation.project.title),
            start=reservation.start_at,
            end=reservation.end_at,
            status=reservation.status,
            hours_returned=float(reservation.hours) if reservation.status == "CONFIRMED" else 0,
        )

    def _to_out(
        self, block: MaintenanceBlock, resource: Resource, *, full: bool, count: int | None = None
    ) -> MaintenanceBlockOut:
        creator = self._repository.find_user(block.created_by)
        if full and count is None:
            count = len(self._repository.find_cancelled_by(block.id))
        return MaintenanceBlockOut(
            id=block.id,
            resource=ResourceRef.model_validate(resource),
            work_type=WorkType(block.work_type),
            start=block.start_at,
            end=block.end_at,
            reason=block.reason if full else None,
            status=MaintenanceStatus(block.status),
            created_by=UserRef(id=block.created_by, name=creator.name if creator else ""),
            created_at=block.created_at,
            ended_at=block.ended_at,
            cancelled_reservations_count=count if full else None,
        )
