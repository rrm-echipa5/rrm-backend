"""Schemele JSON ale profilului utilizatorului curent, cu aceleași nume ca în `rrm-api.yaml`."""

from app.modules.resources.schemas import ApiModel, UserRef
from app.modules.users.models import Role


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
