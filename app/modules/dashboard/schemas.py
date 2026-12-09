from datetime import datetime

from app.modules.reservations.schemas import ReservationSummary, ResourceRef
from app.modules.resources.schemas import ApiModel
from app.modules.users.models import Role
from app.modules.users.schemas import ProjectBudgetOut


class MyActivity(ApiModel):
    """Secțiunea solicitantului (`STUDENT`, `RESEARCHER`)."""

    # Cel mult 5 rezervări `CONFIRMED` care nu s-au terminat, în ordinea începerii.
    upcoming_reservations: list[ReservationSummary]
    # Cererile proprii `PENDING` și `PENDING_ADMIN`.
    pending_requests: int
    projects: list[ProjectBudgetOut]


class ApproverActivity(ApiModel):
    """Secțiunea aprobatorului: coordonatorii de echipă și `RESOURCE_ADMIN`."""

    # Aceeași regulă ca `GET /approval-requests` (KAN-103).
    awaiting_my_decision: int
    # Resursele administrate de utilizator aflate în `MAINTENANCE`.
    resources_in_maintenance: list[ResourceRef]


class ResourceCounts(ApiModel):
    """Numărul resurselor (neșterse) pe stare."""

    active: int
    maintenance: int
    faulty: int


class SystemOverview(ApiModel):
    """Secțiunea `SYSTEM_ADMIN`."""

    active_users: int
    resources_by_status: ResourceCounts
    # Rezervările care încep în săptămâna curentă (luni-duminică, ora României), fără cele
    # respinse și anulate.
    reservations_this_week: int


class DashboardSummary(ApiModel):
    """Rezumatul paginii de start (`DashboardSummary`); secțiunile altor roluri sunt `null`."""

    role: Role
    generated_at: datetime
    unread_notifications: int
    my_activity: MyActivity | None = None
    approvals: ApproverActivity | None = None
    system: SystemOverview | None = None
