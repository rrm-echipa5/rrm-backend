"""Schemele JSON ale echipelor, cu aceleași nume ca în `rrm-api.yaml`."""

from datetime import datetime
from typing import Annotated

from pydantic import Field, StringConstraints

from app.modules.resources.schemas import ApiModel, PageMeta, UserRef
from app.modules.users.models import Role
from app.modules.users.schemas import ProjectBudgetOut

TeamName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=150)]


class TeamSummary(ApiModel):
    """O echipă în listă (`TeamSummary`)."""

    id: int
    name: str
    coordinator: UserRef
    members_count: int
    projects_count: int


class TeamSummaryPage(ApiModel):
    """O pagină de echipe (`TeamSummaryPage`)."""

    content: list[TeamSummary]
    page: PageMeta


class TeamMemberOut(ApiModel):
    """Un membru al echipei (`TeamMember`)."""

    user: UserRef
    role: Role
    coordinator: bool
    joined_at: datetime


class TeamDetail(ApiModel):
    """Echipa, cu membrii și proiectele active (`TeamDetail`)."""

    id: int
    name: str
    coordinator: UserRef
    members: list[TeamMemberOut]
    projects: list[ProjectBudgetOut]
    created_at: datetime


class TeamWriteRequest(ApiModel):
    """Numele echipei și, pentru `SYSTEM_ADMIN`, coordonatorul (`TeamWriteRequest`)."""

    name: TeamName
    coordinator_id: Annotated[int, Field(ge=1)] | None = None


class TeamMemberAddRequest(ApiModel):
    """Utilizatorul adăugat în echipă (`TeamMemberAddRequest`)."""

    user_id: Annotated[int, Field(ge=1)]
