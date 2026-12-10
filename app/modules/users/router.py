from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.auth.dependencies import CurrentUser, require_roles
from app.modules.projects.models import Team
from app.modules.resources.router import PROBLEM_RESPONSES
from app.modules.resources.schemas import UserRef
from app.modules.users.models import Role, User
from app.modules.users.repository import UserRepository
from app.modules.users.schemas import CurrentUserOut, ProjectBudgetOut, TeamRef

router = APIRouter(prefix="/users/me", tags=["Autentificare"])

PROFILE_RESPONSES: dict[int | str, dict[str, object]] = {
    status.HTTP_401_UNAUTHORIZED: PROBLEM_RESPONSES[status.HTTP_400_BAD_REQUEST]
    | {"description": "Token lipsă, expirat sau sesiune închisă (`TOKEN_INVALID`)."},
}


def get_user_repository(session: Annotated[Session, Depends(get_session)]) -> UserRepository:
    """Accesul la baza de date pentru cererea curentă."""
    return UserRepository(session)


def team_refs(repository: UserRepository, teams: Sequence[Team]) -> list[TeamRef]:
    """Echipele ca `TeamRef`, cu numele coordonatorului."""
    coordinators = repository.get_users({team.coordinator_id for team in teams})
    return [
        TeamRef(
            id=team.id,
            name=team.name,
            coordinator=UserRef(
                id=team.coordinator_id,
                name=coordinators[team.coordinator_id].name,
                email=coordinators[team.coordinator_id].email,
            ),
        )
        for team in teams
    ]


@router.get("", responses=PROFILE_RESPONSES)
def get_current_user_profile(
    user: CurrentUser,
    repository: Annotated[UserRepository, Depends(get_user_repository)],
) -> CurrentUserOut:
    """Profilul utilizatorului autentificat: nume, e-mail, rol, starea 2FA și echipele lui.

    Frontend-ul îl folosește după login, pentru meniul fiecărui rol. Rol: orice utilizator
    autentificat.
    """
    return CurrentUserOut(
        id=user.id,
        name=user.name,
        email=user.email,
        role=Role(user.role),
        two_factor_enabled=user.two_factor_enabled,
        teams=team_refs(repository, repository.teams_of(user.id)),
    )


@router.get(
    "/projects",
    responses=PROFILE_RESPONSES
    | {status.HTTP_403_FORBIDDEN: PROBLEM_RESPONSES[status.HTTP_403_FORBIDDEN]},
)
def list_my_projects(
    user: Annotated[User, Depends(require_roles(Role.STUDENT, Role.RESEARCHER))],
    repository: Annotated[UserRepository, Depends(get_user_repository)],
) -> list[ProjectBudgetOut]:
    """Proiectele active ale echipelor utilizatorului, cu bugetul de ore.

    Orele consumate sunt cele ale rezervărilor `CONFIRMED`, `IN_PROGRESS` și `COMPLETED`;
    lista alimentează formularul cererii de rezervare. Rol: `STUDENT`, `RESEARCHER` (altfel 403).
    """
    return project_budgets_of(repository, user.id)


def project_budgets_of(repository: UserRepository, user_id: int) -> list[ProjectBudgetOut]:
    """Proiectele active ale echipelor utilizatorului, cu orele rămase (și pentru dashboard)."""
    rows = repository.project_budgets_of(user_id)
    teams = repository.get_teams({row["team_id"] for row in rows})
    refs = {ref.id: ref for ref in team_refs(repository, list(teams.values()))}
    return [
        ProjectBudgetOut(
            id=row["id"],
            title=row["title"],
            team=refs[row["team_id"]],
            budget_hours=float(row["budget_hours"]),
            used_hours=float(row["used_hours"]),
            remaining_hours=float(row["remaining_hours"]),
        )
        for row in rows
    ]
