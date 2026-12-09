from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.auth.dependencies import CurrentUser
from app.modules.resources.router import PROBLEM_RESPONSES
from app.modules.teams.repository import TeamFilter, TeamRepository
from app.modules.teams.schemas import (
    TeamDetail,
    TeamMemberAddRequest,
    TeamMemberOut,
    TeamSummaryPage,
    TeamWriteRequest,
)
from app.modules.teams.service import TeamService

router = APIRouter(prefix="/teams", tags=["Administrare"])


def get_team_service(
    session: Annotated[Session, Depends(get_session)], user: CurrentUser
) -> TeamService:
    """Serviciul echipelor, pentru utilizatorul autentificat (fără token valid: 401)."""
    return TeamService(TeamRepository(session), user)


Service = Annotated[TeamService, Depends(get_team_service)]
TeamId = Annotated[int, Path(ge=1, description="Identificatorul echipei.")]
UserId = Annotated[int, Path(ge=1, description="Identificatorul utilizatorului.")]


@router.get("", responses=PROBLEM_RESPONSES)
def list_teams(
    service: Service,
    q: Annotated[str | None, Query(max_length=100)] = None,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    sort: Annotated[str, Query(pattern=r"^(id|name|createdAt)(,(asc|desc))?$")] = "name,asc",
) -> TeamSummaryPage:
    """Echipele de cercetare, paginate, cu căutare în nume.

    `SYSTEM_ADMIN` vede toate echipele; un cercetător, pe cele din care face parte.
    Roluri: `RESEARCHER`, `SYSTEM_ADMIN`.
    """
    sort_field, _, direction = sort.partition(",")
    team_filter = TeamFilter(
        query=q.strip() if q and q.strip() else None,
        sort_field=sort_field,
        descending=direction == "desc",
    )
    return service.list_teams(team_filter, page, size)


@router.post("", status_code=status.HTTP_201_CREATED, responses=PROBLEM_RESPONSES)
def create_team(
    body: TeamWriteRequest, service: Service, request: Request, response: Response
) -> TeamDetail:
    """Creează o echipă; coordonatorul devine automat membru.

    Un cercetător devine coordonatorul echipei create; `SYSTEM_ADMIN` alege `coordinatorId`
    (un cercetător activ, altfel 422 `INVALID_ROLE`). Nume folosit: 409 `TEAM_NAME_EXISTS`.
    Roluri: `RESEARCHER`, `SYSTEM_ADMIN`.
    """
    team = service.create_team(body)
    response.headers["Location"] = str(request.url_for("get_team", team_id=team.id))
    return team


@router.get("/{team_id}", responses=PROBLEM_RESPONSES)
def get_team(team_id: TeamId, service: Service) -> TeamDetail:
    """Echipa, cu membrii și proiectele active. Roluri: membrii echipei; `SYSTEM_ADMIN`."""
    return service.get_team(team_id)


@router.put("/{team_id}", responses=PROBLEM_RESPONSES)
def update_team(team_id: TeamId, body: TeamWriteRequest, service: Service) -> TeamDetail:
    """Redenumește echipa sau, doar pentru `SYSTEM_ADMIN`, schimbă coordonatorul.

    Noul coordonator trebuie să fie un cercetător activ (altfel 422 `INVALID_ROLE`) și devine
    membru. Roluri: coordonatorul echipei; `SYSTEM_ADMIN`.
    """
    return service.update_team(team_id, body)


@router.post(
    "/{team_id}/members", status_code=status.HTTP_201_CREATED, responses=PROBLEM_RESPONSES
)
def add_team_member(
    team_id: TeamId,
    body: TeamMemberAddRequest,
    service: Service,
    request: Request,
    response: Response,
) -> TeamMemberOut:
    """Adaugă un student sau un cercetător activ în echipă.

    Coduri: 422 `USER_NOT_FOUND`, 422 `INVALID_ROLE`, 409 `MEMBER_EXISTS`.
    Roluri: coordonatorul echipei; `SYSTEM_ADMIN`.
    """
    member = service.add_member(team_id, body.user_id)
    response.headers["Location"] = str(
        request.url_for("remove_team_member", team_id=team_id, user_id=member.user.id)
    )
    return member


@router.delete(
    "/{team_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=PROBLEM_RESPONSES,
)
def remove_team_member(team_id: TeamId, user_id: UserId, service: Service) -> None:
    """Scoate un membru din echipă; rezervările lui confirmate rămân valabile.

    Coordonatorul nu poate fi scos: 409 `INVALID_STATE`. Roluri: coordonatorul; `SYSTEM_ADMIN`.
    """
    service.remove_member(team_id, user_id)
