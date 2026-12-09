from decimal import ROUND_HALF_UP, Decimal

from app.core.errors import BusinessRuleError, ConflictError, ForbiddenError, NotFoundError
from app.modules.projects.models import Project, Team
from app.modules.resources.schemas import UserRef
from app.modules.teams.repository import TeamRepository
from app.modules.teams.schemas import ProjectWriteRequest
from app.modules.teams.service import project_budget
from app.modules.users.models import Role, User
from app.modules.users.schemas import ProjectBudgetOut, TeamRef

CENT = Decimal("0.01")


class ProjectService:
    """Proiectele echipelor și bugetul lor de ore (extensia „Alocare buget de ore pe proiect”).

    Orele consumate și rămase se citesc din vederea `project_budgets`; nu se calculează în cod.
    Proiectele le văd membrii echipei și `SYSTEM_ADMIN`; le creează și le modifică coordonatorul
    echipei și `SYSTEM_ADMIN`.

    Args:
        repository: Accesul la echipe și proiecte în baza de date.
        current_user: Utilizatorul autentificat.
    """

    def __init__(self, repository: TeamRepository, current_user: User) -> None:
        self._repository = repository
        self._current_user = current_user

    @property
    def _is_system_admin(self) -> bool:
        return self._current_user.role == Role.SYSTEM_ADMIN

    def list_projects(self, team_id: int) -> list[ProjectBudgetOut]:
        """Proiectele active ale echipei, după titlu."""
        team = self._team(team_id)
        self._require_member(team)
        ref = self._team_ref(team)
        return [project_budget(row, ref) for row in self._repository.projects(team.id)]

    def get_project(self, project_id: int) -> ProjectBudgetOut:
        """Proiectul, cu bugetul de ore."""
        project = self._project(project_id)
        self._require_member(project.team)
        return self._out(project)

    def create_project(self, team_id: int, body: ProjectWriteRequest) -> ProjectBudgetOut:
        """Adaugă un proiect activ în echipă."""
        team = self._team(team_id, lock=True)
        self._require_coordinator(team)
        self._check_title(team.id, body.title)
        project = self._repository.add_project(
            Project(team_id=team.id, title=body.title, budget_hours=_hours(body.budget_hours))
        )
        self._repository.commit()
        return self._out(project)

    def update_project(self, project_id: int, body: ProjectWriteRequest) -> ProjectBudgetOut:
        """Schimbă titlul sau bugetul; bugetul nu poate coborî sub orele deja consumate."""
        project = self._project(project_id, lock=True)
        self._require_coordinator(project.team)
        self._check_title(project.team_id, body.title, except_project_id=project.id)
        budget = _hours(body.budget_hours)
        current = self._repository.project_budget(project.id)
        used = Decimal(current["used_hours"]) if current is not None else Decimal(0)
        if budget < used:
            raise BusinessRuleError(
                "BUDGET_BELOW_USED",
                f"Bugetul nu poate fi mai mic decât orele deja consumate ({used:g}).",
            )
        project.title = body.title
        project.budget_hours = budget
        self._repository.commit()
        return self._out(project)

    def _team(self, team_id: int, *, lock: bool = False) -> Team:
        team = self._repository.get_team(team_id, lock=lock)
        if team is None:
            raise NotFoundError(f"Echipa {team_id} nu există.")
        return team

    def _project(self, project_id: int, *, lock: bool = False) -> Project:
        project = self._repository.get_project(project_id, lock=lock)
        if project is None:
            raise NotFoundError(f"Proiectul {project_id} nu există.")
        return project

    def _require_member(self, team: Team) -> None:
        if self._is_system_admin:
            return
        if self._repository.membership(team.id, self._current_user.id) is None:
            raise ForbiddenError

    def _require_coordinator(self, team: Team) -> None:
        if not self._is_system_admin and team.coordinator_id != self._current_user.id:
            raise ForbiddenError

    def _check_title(self, team_id: int, title: str, except_project_id: int | None = None) -> None:
        if self._repository.title_taken(team_id, title, except_project_id):
            raise ConflictError(
                "PROJECT_TITLE_EXISTS", "Echipa are deja un proiect cu acest titlu."
            )

    def _team_ref(self, team: Team) -> TeamRef:
        coordinator = self._repository.get_user(team.coordinator_id)
        assert coordinator is not None  # noqa: S101 - cheie străină
        return TeamRef(
            id=team.id,
            name=team.name,
            coordinator=UserRef(id=coordinator.id, name=coordinator.name, email=coordinator.email),
        )

    def _out(self, project: Project) -> ProjectBudgetOut:
        row = self._repository.project_budget(project.id)
        assert row is not None  # noqa: S101 - proiectul există
        return project_budget(row, self._team_ref(project.team))


def _hours(value: float) -> Decimal:
    """Orele ca `numeric(8, 2)`, rotunjite la două zecimale."""
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)
