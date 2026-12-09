from math import ceil

from sqlalchemy import RowMapping

from app.core.errors import (
    BusinessRuleError,
    ConflictError,
    FieldError,
    ForbiddenError,
    NotFoundError,
    ValidationFailedError,
)
from app.modules.projects.models import Team, TeamMember
from app.modules.resources.schemas import PageMeta, UserRef
from app.modules.teams.repository import TeamFilter, TeamRepository
from app.modules.teams.schemas import (
    TeamDetail,
    TeamMemberOut,
    TeamSummary,
    TeamSummaryPage,
    TeamWriteRequest,
)
from app.modules.users.models import Role, User
from app.modules.users.schemas import ProjectBudgetOut, TeamRef

# Rolurile care pot fi membri ai unei echipe (pot solicita rezervări pe proiectele ei).
MEMBER_ROLES = (Role.STUDENT, Role.RESEARCHER)


def _user_ref(user: User) -> UserRef:
    return UserRef(id=user.id, name=user.name, email=user.email)


def project_budget(row: RowMapping, team: TeamRef) -> ProjectBudgetOut:
    """Un rând din vederea `project_budgets` ca `ProjectBudget`."""
    return ProjectBudgetOut(
        id=row["id"],
        title=row["title"],
        team=team,
        budget_hours=float(row["budget_hours"]),
        used_hours=float(row["used_hours"]),
        remaining_hours=float(row["remaining_hours"]),
    )


class TeamService:
    """Echipele de cercetare (cazul de utilizare „Gestionare echipă de cercetare”).

    `SYSTEM_ADMIN` vede și administrează toate echipele și este singurul care schimbă
    coordonatorul. Un cercetător vede echipele din care face parte, poate crea o echipă (devine
    coordonatorul ei) și administrează echipele pe care le coordonează. Coordonatorul este
    întotdeauna și membru.

    Args:
        repository: Accesul la echipe în baza de date.
        current_user: Utilizatorul autentificat.
    """

    def __init__(self, repository: TeamRepository, current_user: User) -> None:
        self._repository = repository
        self._current_user = current_user

    @property
    def _is_system_admin(self) -> bool:
        return self._current_user.role == Role.SYSTEM_ADMIN

    def list_teams(self, team_filter: TeamFilter, page: int, size: int) -> TeamSummaryPage:
        """O pagină de echipe: toate pentru `SYSTEM_ADMIN`, ale sale pentru un cercetător."""
        if not self._is_system_admin:
            if self._current_user.role != Role.RESEARCHER:
                raise ForbiddenError
            team_filter = TeamFilter(
                query=team_filter.query,
                member_id=self._current_user.id,
                sort_field=team_filter.sort_field,
                descending=team_filter.descending,
            )
        teams = self._repository.list_teams(team_filter, page, size)
        total = self._repository.count_teams(team_filter)
        counts = self._repository.counts([team.id for team in teams])
        coordinators = self._repository.get_users({team.coordinator_id for team in teams})
        return TeamSummaryPage(
            content=[
                TeamSummary(
                    id=team.id,
                    name=team.name,
                    coordinator=_user_ref(coordinators[team.coordinator_id]),
                    members_count=counts[team.id][0],
                    projects_count=counts[team.id][1],
                )
                for team in teams
            ],
            page=PageMeta(
                page=page, size=size, total_elements=total, total_pages=ceil(total / size)
            ),
        )

    def get_team(self, team_id: int) -> TeamDetail:
        """Echipa, pentru membrii ei și pentru `SYSTEM_ADMIN`."""
        team = self._find(team_id)
        if (
            not self._is_system_admin
            and self._repository.membership(team.id, self._current_user.id) is None
        ):
            raise ForbiddenError
        return self._detail(team)

    def create_team(self, body: TeamWriteRequest) -> TeamDetail:
        """Creează echipa; coordonatorul (cel care o creează sau ales de admin) devine membru."""
        if self._is_system_admin:
            if body.coordinator_id is None:
                raise ValidationFailedError(
                    [FieldError(field="coordinatorId", message="Alege coordonatorul echipei.")]
                )
            coordinator = self._researcher(body.coordinator_id)
        elif self._current_user.role == Role.RESEARCHER:
            coordinator = self._current_user
        else:
            raise ForbiddenError
        self._check_name(body.name)
        team = self._repository.add_team(Team(name=body.name, coordinator_id=coordinator.id))
        self._repository.add_member(team.id, coordinator.id)
        self._repository.commit()
        return self._detail(team)

    def update_team(self, team_id: int, body: TeamWriteRequest) -> TeamDetail:
        """Redenumește echipa; doar `SYSTEM_ADMIN` schimbă coordonatorul."""
        team = self._find(team_id, lock=True)
        self._require_manager(team)
        changes_coordinator = (
            body.coordinator_id is not None and body.coordinator_id != team.coordinator_id
        )
        if changes_coordinator and not self._is_system_admin:
            raise ForbiddenError("Doar administratorul de sistem poate schimba coordonatorul.")
        self._check_name(body.name, except_team_id=team.id)
        if body.coordinator_id is not None and changes_coordinator:
            coordinator = self._researcher(body.coordinator_id)
            team.coordinator_id = coordinator.id
            if self._repository.membership(team.id, coordinator.id) is None:
                self._repository.add_member(team.id, coordinator.id)
        team.name = body.name
        self._repository.commit()
        return self._detail(team)

    def add_member(self, team_id: int, user_id: int) -> TeamMemberOut:
        """Adaugă un student sau un cercetător activ în echipă."""
        team = self._find(team_id, lock=True)
        self._require_manager(team)
        user = self._repository.get_user(user_id)
        if user is None or not user.is_active:
            raise BusinessRuleError(
                "USER_NOT_FOUND", "Utilizatorul nu există sau este dezactivat."
            )
        if user.role not in MEMBER_ROLES:
            raise BusinessRuleError(
                "INVALID_ROLE", "Doar studenții și cercetătorii pot fi membri ai unei echipe."
            )
        if self._repository.membership(team.id, user.id) is not None:
            raise ConflictError("MEMBER_EXISTS", "Utilizatorul este deja membru al echipei.")
        member = self._repository.add_member(team.id, user.id)
        self._repository.commit()
        return self._member(member, user, team)

    def remove_member(self, team_id: int, user_id: int) -> None:
        """Scoate un membru din echipă; coordonatorul nu poate fi scos."""
        team = self._find(team_id, lock=True)
        self._require_manager(team)
        if self._repository.membership(team.id, user_id) is None:
            raise NotFoundError(f"Utilizatorul {user_id} nu este membru al echipei.")
        if user_id == team.coordinator_id:
            raise ConflictError(
                "INVALID_STATE",
                "Coordonatorul nu poate fi scos din echipă; schimbă mai întâi coordonatorul.",
            )
        self._repository.remove_member(team.id, user_id)
        self._repository.commit()

    def _find(self, team_id: int, *, lock: bool = False) -> Team:
        team = self._repository.get_team(team_id, lock=lock)
        if team is None:
            raise NotFoundError(f"Echipa {team_id} nu există.")
        return team

    def _require_manager(self, team: Team) -> None:
        if not self._is_system_admin and team.coordinator_id != self._current_user.id:
            raise ForbiddenError

    def _researcher(self, user_id: int) -> User:
        user = self._repository.get_user(user_id)
        if user is None or not user.is_active or user.role != Role.RESEARCHER:
            raise BusinessRuleError(
                "INVALID_ROLE", "Coordonatorul trebuie să fie un cercetător cu contul activ."
            )
        return user

    def _check_name(self, name: str, except_team_id: int | None = None) -> None:
        if self._repository.name_taken(name, except_team_id):
            raise ConflictError("TEAM_NAME_EXISTS", "Există deja o echipă cu acest nume.")

    def _member(self, member: TeamMember, user: User, team: Team) -> TeamMemberOut:
        return TeamMemberOut(
            user=_user_ref(user),
            role=Role(user.role),
            coordinator=user.id == team.coordinator_id,
            joined_at=member.joined_at,
        )

    def _detail(self, team: Team) -> TeamDetail:
        members = self._repository.members(team.id)
        by_id = {user.id: user for _, user in members}
        coordinator = by_id.get(team.coordinator_id) or self._repository.get_user(
            team.coordinator_id
        )
        assert coordinator is not None  # noqa: S101 - cheie străină
        ref = TeamRef(id=team.id, name=team.name, coordinator=_user_ref(coordinator))
        return TeamDetail(
            id=team.id,
            name=team.name,
            coordinator=_user_ref(coordinator),
            members=[self._member(member, user, team) for member, user in members],
            projects=[project_budget(row, ref) for row in self._repository.projects(team.id)],
            created_at=team.created_at,
        )
