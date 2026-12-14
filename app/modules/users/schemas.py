"""Schemele JSON ale profilului utilizatorului curent, cu aceleași nume ca în `rrm-api.yaml`."""

from datetime import datetime
from typing import Annotated

from pydantic import Field, StringConstraints, ValidationInfo, field_validator
from pydantic_core import PydanticCustomError

from app.modules.auth.schemas import EMAIL_PATTERN
from app.modules.resources.schemas import ApiModel, PageMeta, UserRef
from app.modules.users.models import Role
from app.modules.users.passwords import weak_password_reason


class TeamRef(ApiModel):
    """Referința la o echipă, cu coordonatorul ei (`TeamRef`)."""

    id: int
    name: str
    coordinator: UserRef


class CurrentUserOut(ApiModel):
    """Profilul utilizatorului autentificat (`CurrentUser`)."""

    id: int
    name: str
    email: str
    role: Role
    two_factor_enabled: bool
    teams: list[TeamRef]


class ProjectBudgetOut(ApiModel):
    """Proiectul cu bugetul de ore, orele consumate și cele rămase (`ProjectBudget`)."""

    id: int
    title: str
    team: TeamRef
    budget_hours: float
    used_hours: float
    remaining_hours: float


class UserAccount(ApiModel):
    """Contul unui utilizator, în ecranul „Utilizatori și roluri” (`UserAccount`)."""

    id: int
    name: str
    email: str
    role: Role
    is_active: bool
    # Doar pentru `SYSTEM_ADMIN`; pentru căutarea coordonatorilor și administratorilor e `null`.
    two_factor_enabled: bool | None
    teams: list[TeamRef]
    created_at: datetime


class UserAccountPage(ApiModel):
    """O pagină de utilizatori (`UserAccountPage`)."""

    content: list[UserAccount]
    page: PageMeta


class UserCreateRequest(ApiModel):
    """Corpul `POST /users` (`UserCreateRequest`)."""

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=150)]
    email: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=254, pattern=EMAIL_PATTERN)
    ]
    role: Role
    # Aceeași limită de sus ca la login: evită hash-uri Argon2 pe texte foarte lungi.
    password: str = Field(min_length=8, max_length=128)

    @field_validator("password")
    @classmethod
    def password_is_not_trivial(cls, password: str, info: ValidationInfo) -> str:
        """Refuză parolele triviale, cu mesajul pe câmpul `password` (KAN-251)."""
        reason = weak_password_reason(password, info.data.get("email"))
        if reason is not None:
            raise PydanticCustomError("weak_password", reason)
        return password


class UserUpdateRequest(ApiModel):
    """Corpul `PUT /users/{userId}` (`UserUpdateRequest`)."""

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=150)]
    email: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=254, pattern=EMAIL_PATTERN)
    ]
    role: Role
    is_active: bool
