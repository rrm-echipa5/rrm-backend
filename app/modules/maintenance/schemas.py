"""Schemele JSON ale mentenanței, cu aceleași nume și limite ca în `rrm-api.yaml`."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import AwareDatetime, Field, StringConstraints

from app.modules.reservations.schemas import ProjectRef
from app.modules.resources.schemas import ApiModel, PageMeta, ResourceRef, UserRef


class WorkType(StrEnum):
    """Enumerarea `TipLucrare`."""

    MAINTENANCE = "MAINTENANCE"
    CALIBRATION = "CALIBRATION"


class MaintenanceStatus(StrEnum):
    """Starea unei blocări (`MaintenanceStatus`)."""

    SCHEDULED = "SCHEDULED"
    ACTIVE = "ACTIVE"
    ENDED = "ENDED"
    CANCELLED = "CANCELLED"


class InProgressHandling(StrEnum):
    """Ce se întâmplă cu o sesiune `IN_PROGRESS` din intervalul blocării."""

    POSTPONE_START = "POSTPONE_START"
    INTERRUPT = "INTERRUPT"


class MaintenanceRequest(ApiModel):
    """Datele blocării, la previzualizare, creare și modificare (`MaintenanceRequest`)."""

    work_type: WorkType
    start: AwareDatetime
    # Lipsă sau `null`: durată nedeterminată (resursa rămâne defectă până la `.../end`).
    end: AwareDatetime | None = None
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]
    in_progress_handling: InProgressHandling | None = None
    notify_by_email: bool = True


class AffectedReservation(ApiModel):
    """O rezervare sau o cerere afectată de blocare (`AffectedReservation`)."""

    id: int
    requester: UserRef
    coordinator: UserRef | None = None
    project: ProjectRef
    start: datetime
    end: datetime
    # Statusul înainte de anulare.
    status: str
    # Orele care revin în bugetul proiectului (doar pentru rezervările `CONFIRMED`).
    hours_returned: float = 0


class MaintenancePreview(ApiModel):
    """Rezultatul previzualizării, fără nicio modificare (`MaintenancePreview`)."""

    resource: ResourceRef
    work_type: WorkType
    start: datetime
    end: datetime | None
    affected_reservations: list[AffectedReservation]
    in_progress_reservation: AffectedReservation | None = None
    total_hours_returned: float = Field(ge=0)


class MaintenanceBlockOut(ApiModel):
    """O blocare pentru mentenanță sau calibrare (`MaintenanceBlock`).

    `reason` și `cancelledReservationsCount` apar doar pentru administratorul resursei și
    `SYSTEM_ADMIN`.
    """

    id: int
    resource: ResourceRef
    work_type: WorkType
    start: datetime
    end: datetime | None
    reason: str | None = None
    status: MaintenanceStatus
    created_by: UserRef
    created_at: datetime
    ended_at: datetime | None = None
    cancelled_reservations_count: int | None = None


class MaintenanceResult(ApiModel):
    """Blocarea, cu rezervările anulate din cauza ei (`MaintenanceResult`)."""

    maintenance: MaintenanceBlockOut
    cancelled_reservations: list[AffectedReservation]
    notifications_queued: int = 0


class MaintenanceBlockPage(ApiModel):
    """O pagină de blocări (`MaintenanceBlockPage`)."""

    content: list[MaintenanceBlockOut]
    page: PageMeta
