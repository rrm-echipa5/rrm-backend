"""Blocarea resurselor pentru mentenanță (cazul de utilizare 2.3, diagrama de secvențe 6.3)."""

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http import HTTPStatus

from app.core.errors import (
    ApiError,
    BusinessRuleError,
    ConflictError,
    FieldError,
    ForbiddenError,
    NotFoundError,
    ValidationFailedError,
)
from app.modules.maintenance.models import MaintenanceBlock
from app.modules.maintenance.notices import MaintenanceNotices
from app.modules.maintenance.repository import (
    CANCELLABLE_STATUSES,
    OPEN_STATUSES,
    MaintenanceFilter,
    MaintenanceRepository,
)
from app.modules.maintenance.schemas import (
    AffectedReservation,
    InProgressHandling,
    MaintenanceBlockOut,
    MaintenanceBlockPage,
    MaintenancePreview,
    MaintenanceRequest,
    MaintenanceResult,
    MaintenanceStatus,
    WorkType,
)
from app.modules.notifications.service import NotificationService
from app.modules.reservations.models import Reservation
from app.modules.reservations.schemas import ProjectRef
from app.modules.resources.models import Resource
from app.modules.resources.schemas import PageMeta, ResourceRef, ResourceStatus, UserRef
from app.modules.users.models import Role

# O blocare care începe „acum” ajunge la server cu câteva secunde întârziere; până la 5 minute
# în urmă, începutul nu e considerat în trecut, iar blocarea pornește imediat (`ACTIVE`).
START_NOW_TOLERANCE = timedelta(minutes=5)

# Motivul anulării se salvează în rezervare, cu limita coloanei `cancel_reason`.
CANCEL_REASON_LENGTH = 500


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


@dataclass
class _Applied:
    """Rezultatul aplicării unei blocări: rezervările anulate și notificările trimise."""

    cancelled: list[AffectedReservation] = field(default_factory=list)
    queued: int = 0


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

    # --- KAN-96: blocarea --------------------------------------------------------------------

    def create(self, resource_id: int, request: MaintenanceRequest) -> MaintenanceResult:
        """Salvează blocarea și anulează rezervările din interval, într-o singură tranzacție.

        Notificările pleacă după commit; o eroare la e-mail nu anulează blocarea.
        """
        resource = self._get_resource_to_manage(resource_id, for_update=True)
        now = datetime.now(UTC)
        self._validate_interval(request.start, request.end, now)
        self._check_overlap(resource, request.start, request.end)
        block = MaintenanceBlock(
            resource_id=resource.id,
            work_type=request.work_type.value,
            start_at=request.start,
            end_at=request.end,
            reason=request.reason,
            status=MaintenanceStatus.SCHEDULED.value,
            created_by=self._current_user_id,
        )
        notices = MaintenanceNotices(
            self._repository.session, self._notifications, email=request.notify_by_email
        )
        applied = self._apply(resource, block, request, notices, now, new=True)
        self._repository.commit()
        return MaintenanceResult(
            maintenance=self._to_out(block, resource, full=True),
            cancelled_reservations=applied.cancelled,
            notifications_queued=applied.queued,
        )

    # --- KAN-97: citirea, modificarea, încheierea și anularea -------------------------------

    def get(self, resource_id: int, maintenance_id: int) -> MaintenanceResult:
        """Blocarea, cu rezervările și cererile anulate din cauza ei."""
        resource = self._get_resource_to_view(resource_id)
        block = self._get_block(resource_id, maintenance_id)
        cancelled = self._repository.find_cancelled_by(block.id)
        return MaintenanceResult(
            maintenance=self._to_out(block, resource, full=True),
            cancelled_reservations=[self._cancelled_out(item) for item in cancelled],
        )

    def list_blocks(
        self, maintenance_filter: MaintenanceFilter, page: int, size: int
    ) -> MaintenanceBlockPage:
        """Istoricul blocărilor resursei; motivul doar pentru administratori."""
        resource = self._repository.find_resource(maintenance_filter.resource_id)
        if resource is None:
            raise NotFoundError(f"Resursa {maintenance_filter.resource_id} nu există.")
        full = self._can_view_details(resource)
        blocks, total = self._repository.find_page(maintenance_filter, page, size)
        counts = self._repository.cancelled_counts([block.id for block in blocks]) if full else {}
        return MaintenanceBlockPage(
            content=[
                self._to_out(block, resource, full=full, count=counts.get(block.id, 0))
                for block in blocks
            ],
            page=PageMeta(
                page=page, size=size, total_elements=total, total_pages=math.ceil(total / size)
            ),
        )

    def update(
        self, resource_id: int, maintenance_id: int, request: MaintenanceRequest
    ) -> MaintenanceResult:
        """Modifică o blocare programată sau în curs.

        Extinderea anulează rezervările din partea nouă ca la creare; scurtarea eliberează
        intervalul, fără să refacă rezervările anulate, și îi anunță pe cei afectați.
        """
        resource = self._get_resource_to_manage(resource_id, for_update=True)
        block = self._get_open_block(resource_id, maintenance_id)
        now = datetime.now(UTC)
        if block.status == MaintenanceStatus.ACTIVE and request.start != block.start_at:
            raise ConflictError(
                "INVALID_STATE", "Începutul unei mentenanțe în curs nu se mai poate schimba."
            )
        if block.status == MaintenanceStatus.SCHEDULED:
            self._validate_interval(request.start, request.end, now)
        elif request.end is not None and request.end <= max(block.start_at, now):
            self._end_before_start()
        self._check_overlap(resource, request.start, request.end, exclude_id=block.id)
        notices = MaintenanceNotices(
            self._repository.session, self._notifications, email=request.notify_by_email
        )
        old_start, old_end = block.start_at, block.end_at
        # Doar rezervările acoperite de intervalul vechi și eliberate acum de cel nou; cele
        # eliberate la o modificare anterioară au fost deja anunțate.
        previous = [
            reservation
            for reservation in self._repository.find_cancelled_by(block.id)
            if _overlaps(reservation, old_start, old_end)
        ]
        block.work_type = request.work_type.value
        block.reason = request.reason
        applied = self._apply(resource, block, request, notices, now, new=False)
        for reservation in previous:
            if not _overlaps(reservation, block.start_at, block.end_at):
                notices.freed(reservation, block, resource)
        self._repository.commit()
        return MaintenanceResult(
            maintenance=self._to_out(block, resource, full=True),
            cancelled_reservations=applied.cancelled,
            notifications_queued=notices.queued,
        )

    def end(self, resource_id: int, maintenance_id: int) -> MaintenanceBlockOut:
        """Încheie acum o blocare în curs; resursa revine în `ACTIVE` (și din `FAULTY`)."""
        resource = self._get_resource_to_manage(resource_id, for_update=True)
        block = self._get_block(resource_id, maintenance_id)
        if block.status != MaintenanceStatus.ACTIVE:
            raise ConflictError(
                "INVALID_STATE",
                "Doar o mentenanță în curs se poate încheia; una programată se anulează.",
            )
        now = datetime.now(UTC)
        finish_block(self._repository, block, resource, now)
        self._repository.commit()
        return self._to_out(block, resource, full=True)

    def cancel(self, resource_id: int, maintenance_id: int) -> MaintenanceBlockOut:
        """Anulează o blocare programată; cei ale căror rezervări au fost anulate sunt anunțați."""
        resource = self._get_resource_to_manage(resource_id, for_update=True)
        block = self._get_block(resource_id, maintenance_id)
        if block.status != MaintenanceStatus.SCHEDULED:
            raise ConflictError(
                "INVALID_STATE",
                "Doar o mentenanță programată se poate anula; una în curs se încheie.",
            )
        block.status = MaintenanceStatus.CANCELLED.value
        block.cancelled_at = datetime.now(UTC)
        notices = MaintenanceNotices(self._repository.session, self._notifications, email=True)
        for reservation in self._repository.find_cancelled_by(block.id):
            notices.freed(reservation, block, resource)
        self._repository.commit()
        return self._to_out(block, resource, full=True)

    # --- Aplicarea blocării ------------------------------------------------------------------

    def _apply(
        self,
        resource: Resource,
        block: MaintenanceBlock,
        request: MaintenanceRequest,
        notices: MaintenanceNotices,
        now: datetime,
        *,
        new: bool,
    ) -> _Applied:
        """Tratează sesiunea în desfășurare, salvează intervalul și anulează rezervările din el."""
        start = request.start
        affected = self._affected(resource.id, start, request.end)
        interrupted = None
        if affected.in_progress is not None:
            start, interrupted = self._handle_in_progress(affected.in_progress, request, now)
            affected = self._affected(resource.id, start, request.end)
        block.start_at = start
        block.end_at = request.end
        if new:
            if start <= now:
                block.status = MaintenanceStatus.ACTIVE.value
            self._repository.add(block)
        if block.status == MaintenanceStatus.ACTIVE:
            resource.status = (
                ResourceStatus.MAINTENANCE if request.end is not None else ResourceStatus.FAULTY
            )
        applied = _Applied()
        for reservation in affected.reservations:
            applied.cancelled.append(self._to_affected(reservation))
            reservation.status = "CANCELLED"
            reservation.cancelled_at = now
            reservation.cancelled_by_id = self._current_user_id
            reservation.cancel_reason = f"Mentenanță: {block.reason}"[:CANCEL_REASON_LENGTH]
            reservation.maintenance_id = block.id
        # Sloturile alternative se caută după ce blocarea și anulările sunt în tranzacție.
        self._repository.flush()
        for reservation in affected.reservations:
            notices.cancelled(reservation, block, resource)
        if interrupted is not None:
            notices.interrupted(interrupted, block, resource)
        applied.queued = notices.queued
        return applied

    def _handle_in_progress(
        self, session: Reservation, request: MaintenanceRequest, now: datetime
    ) -> tuple[datetime, Reservation | None]:
        """Amână începutul după sesiune sau încheie sesiunea acum (`inProgressHandling`)."""
        if request.in_progress_handling is None:
            raise BusinessRuleError(
                "SESSION_IN_PROGRESS",
                f"{session.requester.name} folosește resursa acum, până la "
                f"{session.end_at:%H:%M}. Alege dacă amâni mentenanța sau întrerupi sesiunea.",
            )
        if request.in_progress_handling == InProgressHandling.POSTPONE_START:
            if request.end is not None and request.end <= session.end_at:
                self._end_before_start("Sesiunea în desfășurare se termină după mentenanță.")
            return session.end_at, None
        session.status = "COMPLETED"
        session.check_out_at = now
        return request.start, session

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

    def _get_resource_to_view(self, resource_id: int) -> Resource:
        resource = self._repository.find_resource(resource_id)
        if resource is None:
            raise NotFoundError(f"Resursa {resource_id} nu există.")
        if not self._can_view_details(resource):
            raise ForbiddenError("Doar administratorul resursei vede detaliile mentenanței.")
        return resource

    def _can_view_details(self, resource: Resource) -> bool:
        if resource.administrator_id == self._current_user_id:
            return True
        user = self._repository.find_user(self._current_user_id)
        return user is not None and user.role == Role.SYSTEM_ADMIN

    def _get_block(self, resource_id: int, maintenance_id: int) -> MaintenanceBlock:
        block = self._repository.find_block(resource_id, maintenance_id)
        if block is None:
            raise NotFoundError(
                f"Mentenanța {maintenance_id} nu există pentru resursa {resource_id}."
            )
        return block

    def _get_open_block(self, resource_id: int, maintenance_id: int) -> MaintenanceBlock:
        block = self._get_block(resource_id, maintenance_id)
        if block.status not in OPEN_STATUSES:
            raise ConflictError(
                "INVALID_STATE", "O mentenanță încheiată sau anulată nu se mai modifică."
            )
        return block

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

    def _cancelled_out(self, reservation: Reservation) -> AffectedReservation:
        """Rezervarea anulată de blocare; orele returnate sunt cele ale rezervării confirmate."""
        affected = self._to_affected(reservation)
        affected.status = "CANCELLED"
        affected.hours_returned = float(reservation.hours)
        return affected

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


def _overlaps(reservation: Reservation, start: datetime, end: datetime | None) -> bool:
    return reservation.end_at > start and (end is None or reservation.start_at < end)


def finish_block(
    repository: MaintenanceRepository, block: MaintenanceBlock, resource: Resource, now: datetime
) -> None:
    """Încheie blocarea la `now`; resursa revine în `ACTIVE` dacă nu are altă blocare în curs.

    Un sfârșit din viitor sau lipsă devine `now`, ca intervalul rămas să fie din nou liber.
    """
    block.status = MaintenanceStatus.ENDED.value
    block.ended_at = now
    if block.end_at is None or block.end_at > now:
        block.end_at = max(now, block.start_at + timedelta(seconds=1))
    if not repository.has_other_active_block(resource.id, block.id):
        resource.status = ResourceStatus.ACTIVE
