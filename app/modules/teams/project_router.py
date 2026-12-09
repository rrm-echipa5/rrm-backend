from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request, Response, status
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.auth.dependencies import CurrentUser
from app.modules.resources.router import PROBLEM_RESPONSES
from app.modules.teams.project_service import ProjectService
from app.modules.teams.repository import TeamRepository
from app.modules.teams.schemas import ProjectWriteRequest
from app.modules.users.schemas import ProjectBudgetOut

router = APIRouter(tags=["Administrare"])


def get_project_service(
    session: Annotated[Session, Depends(get_session)], user: CurrentUser
) -> ProjectService:
    """Serviciul proiectelor, pentru utilizatorul autentificat (fără token valid: 401)."""
    return ProjectService(TeamRepository(session), user)


Service = Annotated[ProjectService, Depends(get_project_service)]
TeamId = Annotated[int, Path(ge=1, description="Identificatorul echipei.")]
ProjectId = Annotated[int, Path(ge=1, description="Identificatorul proiectului.")]


@router.get("/teams/{team_id}/projects", responses=PROBLEM_RESPONSES)
def list_team_projects(team_id: TeamId, service: Service) -> list[ProjectBudgetOut]:
    """Proiectele active ale echipei, cu bugetul. Roluri: membrii echipei; `SYSTEM_ADMIN`."""
    return service.list_projects(team_id)


@router.post(
    "/teams/{team_id}/projects", status_code=status.HTTP_201_CREATED, responses=PROBLEM_RESPONSES
)
def create_project(
    team_id: TeamId,
    body: ProjectWriteRequest,
    service: Service,
    request: Request,
    response: Response,
) -> ProjectBudgetOut:
    """Adaugă un proiect cu buget de ore.

    Titlu folosit în echipă (indiferent de majuscule): 409 `PROJECT_TITLE_EXISTS`.
    Roluri: coordonatorul echipei; `SYSTEM_ADMIN`.
    """
    project = service.create_project(team_id, body)
    response.headers["Location"] = str(request.url_for("get_project", project_id=project.id))
    return project


@router.get("/projects/{project_id}", responses=PROBLEM_RESPONSES)
def get_project(project_id: ProjectId, service: Service) -> ProjectBudgetOut:
    """Proiectul, cu bugetul de ore. Roluri: membrii echipei proiectului; `SYSTEM_ADMIN`."""
    return service.get_project(project_id)


@router.put("/projects/{project_id}", responses=PROBLEM_RESPONSES)
def update_project(
    project_id: ProjectId, body: ProjectWriteRequest, service: Service
) -> ProjectBudgetOut:
    """Schimbă titlul sau bugetul de ore; noul buget se aplică cererilor aprobate de acum.

    Buget sub orele consumate: 422 `BUDGET_BELOW_USED`; titlu folosit: 409 `PROJECT_TITLE_EXISTS`.
    Roluri: coordonatorul echipei proiectului; `SYSTEM_ADMIN`.
    """
    return service.update_project(project_id, body)
