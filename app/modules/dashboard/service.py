from datetime import datetime, time, timedelta

from sqlalchemy.orm import Session

from app.core.errors import TokenInvalidError
from app.modules.approvals.repository import ApprovalRepository, ApprovalRequestFilter
from app.modules.approvals.service import ApprovalService
from app.modules.dashboard.schemas import (
    ApproverActivity,
    DashboardSummary,
    MyActivity,
    ResourceCounts,
    SystemOverview,
)
from app.modules.notifications.repository import NotificationRepository
from app.modules.reservations.models import ReservationStatus
from app.modules.reservations.repository import ReservationFilter, ReservationRepository
from app.modules.reservations.schemas import ResourceRef
from app.modules.reservations.service import LOCAL_TIMEZONE, ReservationService
from app.modules.resources.repository import ResourceFilter, ResourceRepository
from app.modules.resources.schemas import ResourceStatus
from app.modules.users.models import Role, User
from app.modules.users.repository import UserFilter, UserRepository
from app.modules.users.router import project_budgets_of

UPCOMING_LIMIT = 5
# Destul pentru toate resursele unui administrator; pagina de start nu le paginează.
MAINTENANCE_LIMIT = 100
REQUESTER_ROLES = frozenset({Role.STUDENT, Role.RESEARCHER})
PENDING_STATUSES = (ReservationStatus.PENDING, ReservationStatus.PENDING_ADMIN)
# Rezervările „din săptămână”: tot ce n-a fost respins sau anulat.
WEEK_STATUSES = (
    ReservationStatus.PENDING,
    ReservationStatus.PENDING_ADMIN,
    ReservationStatus.CONFIRMED,
    ReservationStatus.IN_PROGRESS,
    ReservationStatus.COMPLETED,
)


class DashboardService:
    """Rezumatul pentru pagina de start (KAN-226), cu secțiuni după rol.

    Datele vin din serviciile și depozitele existente (rezervări, aprobări, proiecte,
    resurse, utilizatori, notificări), nu din interogări proprii.

    Args:
        session: Sesiunea cererii curente.
        user_id: Utilizatorul autentificat.
        now: Momentul cererii (injectat, ca testele să nu depindă de ceas).
    """

    def __init__(self, session: Session, user_id: int, now: datetime) -> None:
        self._session = session
        self._user_id = user_id
        self._now = now
        self._users = UserRepository(session)

    def summary(self) -> DashboardSummary:
        """Secțiunile vizibile utilizatorului curent; celelalte rămân `null`."""
        user = self._users.get_user(self._user_id)
        if user is None:
            raise TokenInvalidError
        role = Role(user.role)
        return DashboardSummary(
            role=role,
            generated_at=self._now,
            unread_notifications=NotificationRepository(self._session).count_unread(user.id),
            my_activity=self._my_activity(user) if role in REQUESTER_ROLES else None,
            approvals=self._approvals(user) if self._is_approver(user) else None,
            system=self._system() if role == Role.SYSTEM_ADMIN else None,
        )

    def _my_activity(self, user: User) -> MyActivity:
        reservations = ReservationService(ReservationRepository(self._session), user.id)
        upcoming = reservations.list_my_reservations(
            ReservationFilter(
                requester_id=user.id,
                statuses=(ReservationStatus.CONFIRMED,),
                ends_after=self._now,
                sort_field="start",
                descending=False,
            ),
            0,
            UPCOMING_LIMIT,
        )
        pending = reservations.list_my_reservations(
            ReservationFilter(requester_id=user.id, statuses=PENDING_STATUSES), 0, 1
        )
        return MyActivity(
            upcoming_reservations=upcoming.content,
            pending_requests=pending.page.total_elements,
            projects=project_budgets_of(self._users, user.id),
        )

    def _is_approver(self, user: User) -> bool:
        if user.role == Role.RESOURCE_ADMIN:
            return True
        if user.role != Role.RESEARCHER:
            return False
        return any(team.coordinator_id == user.id for team in self._users.teams_of(user.id))

    def _approvals(self, user: User) -> ApproverActivity:
        approvals = ApprovalService(ApprovalRepository(self._session), user.id)
        awaiting = approvals.list_requests(ApprovalRequestFilter(approver_id=user.id), 0, 1)
        in_maintenance, _ = ResourceRepository(self._session).find_page(
            ResourceFilter(statuses=(ResourceStatus.MAINTENANCE,), administrator_id=user.id),
            0,
            MAINTENANCE_LIMIT,
        )
        return ApproverActivity(
            awaiting_my_decision=awaiting.page.total_elements,
            resources_in_maintenance=[
                ResourceRef(id=resource.id, name=resource.name) for resource in in_maintenance
            ],
        )

    def _system(self) -> SystemOverview:
        resources = ResourceRepository(self._session)

        def count(status: ResourceStatus) -> int:
            return resources.find_page(ResourceFilter(statuses=(status,)), 0, 1)[1]

        local_today = self._now.astimezone(LOCAL_TIMEZONE).date()
        monday = local_today - timedelta(days=local_today.weekday())
        week_start = datetime.combine(monday, time.min, tzinfo=LOCAL_TIMEZONE)
        week_end = datetime.combine(monday + timedelta(days=7), time.min, tzinfo=LOCAL_TIMEZONE)
        return SystemOverview(
            active_users=self._users.count_users(UserFilter(active=True)),
            resources_by_status=ResourceCounts(
                active=count(ResourceStatus.ACTIVE),
                maintenance=count(ResourceStatus.MAINTENANCE),
                faulty=count(ResourceStatus.FAULTY),
            ),
            reservations_this_week=ReservationRepository(self._session).count_starting_between(
                week_start, week_end, WEEK_STATUSES
            ),
        )
