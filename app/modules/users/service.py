from collections.abc import Sequence
from datetime import UTC, datetime
from math import ceil

from app.core.errors import BusinessRuleError, ConflictError, ForbiddenError, NotFoundError
from app.modules.auth.security import password_hash
from app.modules.notifications.models import Notification, NotificationChannel, NotificationType
from app.modules.projects.models import Team
from app.modules.reservations.models import Reservation, ReservationStatus
from app.modules.reservations.service import LOCAL_TIMEZONE
from app.modules.resources.schemas import PageMeta, UserRef
from app.modules.users.models import Role, User
from app.modules.users.repository import UserFilter, UserRepository
from app.modules.users.schemas import (
    TeamRef,
    UserAccount,
    UserAccountPage,
    UserCreateRequest,
    UserUpdateRequest,
)

# Motivul anulării rezervărilor viitoare ale unui cont dezactivat (KAN-248).
DEACTIVATION_REASON = "Contul solicitantului a fost dezactivat."

# Rolurile care pot căuta în lista utilizatorilor, fără câmpurile de administrare.
SEARCH_ROLES = (Role.RESEARCHER, Role.RESOURCE_ADMIN)


class UserAdminService:
    """Conturile și rolurile (cazul de utilizare „Gestionare utilizatori și roluri”).

    `SYSTEM_ADMIN` vede toate conturile, le creează și le modifică. Cercetătorii și administratorii
    de resursă doar caută conturi active (la adăugarea unui membru sau la acordarea unei
    certificări), fără starea verificării în 2 pași. Conturile nu se șterg: dezactivarea închide
    sesiunile deschise și anulează cererile și rezervările care n-au început (KAN-248).

    Args:
        repository: Accesul la utilizatori în baza de date.
        current_user: Utilizatorul autentificat.
    """

    def __init__(self, repository: UserRepository, current_user: User) -> None:
        self._repository = repository
        self._current_user = current_user

    @property
    def _is_system_admin(self) -> bool:
        return self._current_user.role == Role.SYSTEM_ADMIN

    def _require_system_admin(self) -> None:
        if not self._is_system_admin:
            raise ForbiddenError

    def list_users(self, user_filter: UserFilter, page: int, size: int) -> UserAccountPage:
        """O pagină de utilizatori; pentru căutare (fără `SYSTEM_ADMIN`) doar conturile active."""
        if not self._is_system_admin:
            if self._current_user.role not in SEARCH_ROLES:
                raise ForbiddenError
            user_filter = UserFilter(
                query=user_filter.query,
                roles=user_filter.roles,
                active=True,
                sort_field=user_filter.sort_field,
                descending=user_filter.descending,
            )
        users = self._repository.list_users(user_filter, page, size)
        total = self._repository.count_users(user_filter)
        return UserAccountPage(
            content=self._accounts(users),
            page=PageMeta(
                page=page, size=size, total_elements=total, total_pages=ceil(total / size)
            ),
        )

    def get_user(self, user_id: int) -> UserAccount:
        """Contul utilizatorului (doar `SYSTEM_ADMIN`)."""
        self._require_system_admin()
        return self._accounts([self._find(user_id)])[0]

    def create_user(self, body: UserCreateRequest) -> UserAccount:
        """Creează un cont activ, fără 2FA, cu parola inițială salvată ca hash Argon2."""
        self._require_system_admin()
        if self._repository.email_taken(body.email):
            raise ConflictError("EMAIL_EXISTS", "Există deja un cont cu acest e-mail.")
        user = self._repository.add_user(
            User(
                name=body.name,
                email=body.email,
                role=body.role.value,
                password_hash=password_hash.hash(body.password),
            )
        )
        self._repository.commit()
        return self._accounts([user])[0]

    def update_user(self, user_id: int, body: UserUpdateRequest) -> UserAccount:
        """Modifică numele, e-mailul, rolul sau starea contului, cu regulile din `rrm-api.yaml`."""
        self._require_system_admin()
        user = self._repository.lock_user(user_id)
        if user is None:
            raise NotFoundError(f"Utilizatorul {user_id} nu există.")
        if self._repository.email_taken(body.email, except_user_id=user.id):
            raise ConflictError("EMAIL_EXISTS", "Există deja un cont cu acest e-mail.")
        role_changes = body.role != user.role
        deactivates = user.is_active and not body.is_active
        if (role_changes or deactivates) and self._repository.has_responsibilities(user.id):
            raise BusinessRuleError(
                "USER_HAS_RESPONSIBILITIES",
                "Utilizatorul coordonează o echipă sau administrează resurse; "
                "predă-le mai întâi altcuiva.",
            )
        if (
            (role_changes or deactivates)
            and user.role == Role.SYSTEM_ADMIN
            and user.is_active
            and self._repository.count_active_system_admins() <= 1
        ):
            raise BusinessRuleError(
                "LAST_SYSTEM_ADMIN", "Este ultimul administrator de sistem activ."
            )
        now = datetime.now(UTC)
        user.name = body.name
        user.email = body.email
        user.role = body.role.value
        user.is_active = body.is_active
        user.updated_at = now
        if deactivates:
            self._repository.revoke_sessions(user.id, now)
            self._cancel_upcoming_reservations(user, now)
        self._repository.touch(user)
        self._repository.commit()
        return self._accounts([user])[0]

    def _cancel_upcoming_reservations(self, user: User, now: datetime) -> None:
        """Anulează rezervările viitoare ale contului dezactivat, care altfel ar bloca resursa.

        Titularul nu se mai poate autentifica să le folosească sau să le anuleze. Aprobatorul
        care avea de decis o cerere primește o notificare în aplicație.
        """
        notices = []
        for reservation in self._repository.lock_upcoming_reservations(user.id, now):
            approver_id = {
                ReservationStatus.PENDING: reservation.project.team.coordinator_id,
                ReservationStatus.PENDING_ADMIN: reservation.resource.administrator_id,
            }.get(ReservationStatus(reservation.status))
            reservation.status = ReservationStatus.CANCELLED
            reservation.cancelled_at = now
            reservation.cancelled_by_id = self._current_user.id
            reservation.cancel_reason = DEACTIVATION_REASON
            if approver_id is not None and approver_id != self._current_user.id:
                notices.append(self._cancellation_notice(reservation, user, approver_id))
        self._repository.add_notifications(notices)

    @staticmethod
    def _cancellation_notice(
        reservation: Reservation, user: User, approver_id: int
    ) -> Notification:
        start = reservation.start_at.astimezone(LOCAL_TIMEZONE)
        end = reservation.end_at.astimezone(LOCAL_TIMEZONE)
        return Notification(
            recipient_id=approver_id,
            channel=NotificationChannel.IN_APP,
            type=NotificationType.RESERVATION_CANCELLED,
            title=f"Cerere anulată: {reservation.resource.name}",
            body=(
                f"Cererea lui {user.name} pentru {reservation.resource.name} din "
                f"{start:%d.%m.%Y}, {start:%H:%M}-{end:%H:%M} a fost anulată: "
                f"{DEACTIVATION_REASON[0].lower()}{DEACTIVATION_REASON[1:]}"
            ),
            reservation_id=reservation.id,
        )

    def _find(self, user_id: int) -> User:
        user = self._repository.get_user(user_id)
        if user is None:
            raise NotFoundError(f"Utilizatorul {user_id} nu există.")
        return user

    def _accounts(self, users: Sequence[User]) -> list[UserAccount]:
        teams = self._repository.teams_by_member([user.id for user in users])
        all_teams = [team for user_teams in teams.values() for team in user_teams]
        coordinators = self._repository.get_users({team.coordinator_id for team in all_teams})
        return [
            UserAccount(
                id=user.id,
                name=user.name,
                email=user.email,
                role=Role(user.role),
                is_active=user.is_active,
                two_factor_enabled=user.two_factor_enabled if self._is_system_admin else None,
                teams=[self._team_ref(team, coordinators) for team in teams[user.id]],
                created_at=user.created_at,
            )
            for user in users
        ]

    @staticmethod
    def _team_ref(team: Team, coordinators: dict[int, User]) -> TeamRef:
        coordinator = coordinators[team.coordinator_id]
        return TeamRef(
            id=team.id,
            name=team.name,
            coordinator=UserRef(id=coordinator.id, name=coordinator.name, email=coordinator.email),
        )
