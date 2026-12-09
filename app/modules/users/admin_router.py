from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.auth.dependencies import CurrentUser
from app.modules.resources.router import PROBLEM_RESPONSES
from app.modules.users.models import Role
from app.modules.users.repository import UserFilter, UserRepository
from app.modules.users.schemas import (
    UserAccount,
    UserAccountPage,
    UserCreateRequest,
    UserUpdateRequest,
)
from app.modules.users.service import UserAdminService

router = APIRouter(prefix="/users", tags=["Administrare"])


def get_user_admin_service(
    session: Annotated[Session, Depends(get_session)], user: CurrentUser
) -> UserAdminService:
    """Serviciul conturilor, pentru utilizatorul autentificat (fără token valid: 401)."""
    return UserAdminService(UserRepository(session), user)


Service = Annotated[UserAdminService, Depends(get_user_admin_service)]
UserId = Annotated[int, Path(ge=1, description="Identificatorul utilizatorului.")]


@router.get("", responses=PROBLEM_RESPONSES)
def list_users(  # noqa: PLR0913 - parametrii de filtrare din rrm-api.yaml
    service: Service,
    q: Annotated[str | None, Query(max_length=100)] = None,
    roles: Annotated[list[Role] | None, Query(alias="role")] = None,
    active: bool | None = None,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    sort: Annotated[
        str, Query(pattern=r"^(id|name|email|role|createdAt)(,(asc|desc))?$")
    ] = "name,asc",
) -> UserAccountPage:
    """Lista utilizatorilor, paginată, cu căutare în nume și e-mail și filtre pe rol și stare.

    Rol: `SYSTEM_ADMIN` vede toate conturile și starea 2FA. `RESEARCHER` și `RESOURCE_ADMIN`
    doar caută: văd conturile active, cu `twoFactorEnabled: null`, iar `active` este ignorat.
    """
    sort_field, _, direction = sort.partition(",")
    user_filter = UserFilter(
        query=q.strip() if q and q.strip() else None,
        roles=tuple(dict.fromkeys(roles or ())),
        active=active,
        sort_field=sort_field,
        descending=direction == "desc",
    )
    return service.list_users(user_filter, page, size)


@router.post("", status_code=status.HTTP_201_CREATED, responses=PROBLEM_RESPONSES)
def create_user(
    body: UserCreateRequest, service: Service, request: Request, response: Response
) -> UserAccount:
    """Creează un cont activ, fără 2FA; parola se salvează doar ca hash Argon2.

    E-mail deja folosit (indiferent de majuscule): 409 `EMAIL_EXISTS`. Rol: `SYSTEM_ADMIN`.
    """
    account = service.create_user(body)
    response.headers["Location"] = str(request.url_for("get_user", user_id=account.id))
    return account


@router.get("/{user_id}", responses=PROBLEM_RESPONSES)
def get_user(user_id: UserId, service: Service) -> UserAccount:
    """Contul unui utilizator. Rol: `SYSTEM_ADMIN`."""
    return service.get_user(user_id)


@router.put("/{user_id}", responses=PROBLEM_RESPONSES)
def update_user(user_id: UserId, body: UserUpdateRequest, service: Service) -> UserAccount:
    """Modifică numele, e-mailul, rolul sau starea contului; conturile nu se șterg.

    `isActive: false` închide sesiunile deschise ale contului. Coduri: 409 `EMAIL_EXISTS`,
    422 `USER_HAS_RESPONSIBILITIES` (coordonează o echipă sau administrează resurse),
    422 `LAST_SYSTEM_ADMIN`. Rol: `SYSTEM_ADMIN`.
    """
    return service.update_user(user_id, body)
