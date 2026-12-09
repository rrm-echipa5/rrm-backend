from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import RowMapping, Select, delete, func, select, text
from sqlalchemy.orm import InstrumentedAttribute, Session

from app.modules.projects.models import Project, Team, TeamMember
from app.modules.users.models import User

SORT_COLUMNS: dict[str, InstrumentedAttribute[Any]] = {
    "id": Team.id,
    "name": Team.name,
    "createdAt": Team.created_at,
}

# Proiectele active ale unei echipe, cu orele din vederea `project_budgets`.
TEAM_PROJECTS_QUERY = text(
    """
    SELECT b.id, b.title, b.team_id, b.budget_hours, b.used_hours, b.remaining_hours
    FROM project_budgets b
    JOIN projects p ON p.id = b.id
    WHERE b.team_id = :team_id AND p.is_active
    ORDER BY b.title, b.id
    """
)

# Bugetul unui singur proiect (activ sau nu), din aceeași vedere.
PROJECT_BUDGET_QUERY = text(
    """
    SELECT b.id, b.title, b.team_id, b.budget_hours, b.used_hours, b.remaining_hours
    FROM project_budgets b
    WHERE b.id = :project_id
    """
)


@dataclass(frozen=True)
class TeamFilter:
    """Filtrele listei de echipe; `member_id` restrânge la echipele unui utilizator."""

    query: str | None = None
    member_id: int | None = None
    sort_field: str = "name"
    descending: bool = False


class TeamRepository:
    """Accesul la echipe, membri și proiectele lor."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def _filtered(self, team_filter: TeamFilter) -> Select[Team]:
        statement = select(Team)
        if team_filter.query:
            statement = statement.where(
                func.lower(Team.name).like(f"%{team_filter.query.lower()}%")
            )
        if team_filter.member_id is not None:
            statement = statement.where(
                Team.id.in_(
                    select(TeamMember.team_id).where(TeamMember.user_id == team_filter.member_id)
                )
            )
        return statement

    def list_teams(self, team_filter: TeamFilter, page: int, size: int) -> Sequence[Team]:
        """O pagină de echipe, ordonată după câmpul cerut (apoi după id)."""
        column = SORT_COLUMNS[team_filter.sort_field]
        order = column.desc() if team_filter.descending else column.asc()
        return self.session.scalars(
            self._filtered(team_filter).order_by(order, Team.id).offset(page * size).limit(size)
        ).all()

    def count_teams(self, team_filter: TeamFilter) -> int:
        """Numărul de echipe care respectă filtrele."""
        statement = select(func.count()).select_from(self._filtered(team_filter).subquery())
        return self.session.scalar(statement) or 0

    def counts(self, team_ids: Sequence[int]) -> dict[int, tuple[int, int]]:
        """Numărul de membri și de proiecte active ale fiecărei echipe date."""
        if not team_ids:
            return {}
        members: dict[int, int] = dict(
            self.session.execute(
                select(TeamMember.team_id, func.count())
                .where(TeamMember.team_id.in_(team_ids))
                .group_by(TeamMember.team_id)
            ).all()
        )
        projects: dict[int, int] = dict(
            self.session.execute(
                select(Project.team_id, func.count())
                .where(Project.team_id.in_(team_ids), Project.is_active)
                .group_by(Project.team_id)
            ).all()
        )
        return {
            team_id: (members.get(team_id, 0), projects.get(team_id, 0)) for team_id in team_ids
        }

    def get_team(self, team_id: int, *, lock: bool = False) -> Team | None:
        """Echipa cu id-ul dat (blocată pentru modificare, dacă se cere), sau `None`."""
        return self.session.get(Team, team_id, with_for_update=lock)

    def name_taken(self, name: str, except_team_id: int | None = None) -> bool:
        """Există deja o echipă cu acest nume, indiferent de majuscule."""
        statement = select(Team.id).where(func.lower(Team.name) == name.lower())
        if except_team_id is not None:
            statement = statement.where(Team.id != except_team_id)
        return self.session.scalar(statement.limit(1)) is not None

    def members(self, team_id: int) -> Sequence[tuple[TeamMember, User]]:
        """Membrii echipei, cu contul fiecăruia, după nume."""
        rows = self.session.execute(
            select(TeamMember, User)
            .join(User, User.id == TeamMember.user_id)
            .where(TeamMember.team_id == team_id)
            .order_by(User.name, User.id)
        ).all()
        return [(member, user) for member, user in rows]

    def membership(self, team_id: int, user_id: int) -> TeamMember | None:
        """Apartenența utilizatorului la echipă, sau `None`."""
        return self.session.get(TeamMember, (team_id, user_id))

    def projects(self, team_id: int) -> Sequence[RowMapping]:
        """Proiectele active ale echipei, cu bugetul de ore."""
        return self.session.execute(TEAM_PROJECTS_QUERY, {"team_id": team_id}).mappings().all()

    def project_budget(self, project_id: int) -> RowMapping | None:
        """Bugetul de ore al proiectului (buget, ore consumate, ore rămase), sau `None`."""
        return (
            self.session.execute(PROJECT_BUDGET_QUERY, {"project_id": project_id})
            .mappings()
            .one_or_none()
        )

    def get_project(self, project_id: int, *, lock: bool = False) -> Project | None:
        """Proiectul cu id-ul dat (blocat pentru modificare, dacă se cere), sau `None`."""
        statement = select(Project).where(Project.id == project_id)
        if lock:
            # Doar rândul proiectului: echipa vine printr-un LEFT JOIN, care nu se poate bloca.
            statement = statement.with_for_update(of=Project)
        return self.session.scalars(statement).one_or_none()

    def title_taken(self, team_id: int, title: str, except_project_id: int | None = None) -> bool:
        """Echipa are deja un proiect cu acest titlu, indiferent de majuscule."""
        statement = select(Project.id).where(
            Project.team_id == team_id, func.lower(Project.title) == title.lower()
        )
        if except_project_id is not None:
            statement = statement.where(Project.id != except_project_id)
        return self.session.scalar(statement.limit(1)) is not None

    def add_project(self, project: Project) -> Project:
        """Salvează proiectul nou și îi completează id-ul."""
        self.session.add(project)
        self.session.flush()
        return project

    def get_user(self, user_id: int) -> User | None:
        """Utilizatorul cu id-ul dat, sau `None`."""
        return self.session.get(User, user_id)

    def get_users(self, user_ids: set[int]) -> dict[int, User]:
        """Utilizatorii cu identificatorii dați, după id."""
        if not user_ids:
            return {}
        users = self.session.scalars(select(User).where(User.id.in_(user_ids))).all()
        return {user.id: user for user in users}

    def add_team(self, team: Team) -> Team:
        """Salvează echipa nouă și îi completează id-ul și data creării."""
        self.session.add(team)
        self.session.flush()
        self.session.refresh(team)
        return team

    def add_member(self, team_id: int, user_id: int) -> TeamMember:
        """Adaugă utilizatorul în echipă."""
        member = TeamMember(team_id=team_id, user_id=user_id)
        self.session.add(member)
        self.session.flush()
        self.session.refresh(member)
        return member

    def remove_member(self, team_id: int, user_id: int) -> None:
        """Scoate utilizatorul din echipă."""
        self.session.execute(
            delete(TeamMember).where(TeamMember.team_id == team_id, TeamMember.user_id == user_id)
        )

    def commit(self) -> None:
        """Confirmă tranzacția cererii."""
        self.session.commit()
