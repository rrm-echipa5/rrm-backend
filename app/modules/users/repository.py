from collections.abc import Sequence

from sqlalchemy import RowMapping, select, text
from sqlalchemy.orm import Session

from app.modules.projects.models import Team, TeamMember
from app.modules.users.models import User

# Proiectele active ale echipelor din care face parte utilizatorul, cu orele din vederea
# `project_budgets` (consumate = rezervările CONFIRMED, IN_PROGRESS și COMPLETED).
MY_PROJECTS_QUERY = text(
    """
    SELECT b.id, b.title, b.team_id, b.budget_hours, b.used_hours, b.remaining_hours
    FROM project_budgets b
    JOIN projects p ON p.id = b.id
    JOIN team_members m ON m.team_id = b.team_id
    WHERE m.user_id = :user_id AND p.is_active
    ORDER BY b.title, b.id
    """
)


class UserRepository:
    """Accesul la baza de date pentru profilul utilizatorului curent."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def teams_of(self, user_id: int) -> Sequence[Team]:
        """Echipele din care face parte utilizatorul, după nume."""
        return self.session.scalars(
            select(Team)
            .join(TeamMember, TeamMember.team_id == Team.id)
            .where(TeamMember.user_id == user_id)
            .order_by(Team.name, Team.id)
        ).all()

    def project_budgets_of(self, user_id: int) -> Sequence[RowMapping]:
        """Proiectele active ale echipelor utilizatorului, cu bugetul de ore."""
        return self.session.execute(MY_PROJECTS_QUERY, {"user_id": user_id}).mappings().all()

    def get_teams(self, team_ids: set[int]) -> dict[int, Team]:
        """Echipele cu identificatorii dați, după id."""
        if not team_ids:
            return {}
        teams = self.session.scalars(select(Team).where(Team.id.in_(team_ids))).all()
        return {team.id: team for team in teams}

    def get_users(self, user_ids: set[int]) -> dict[int, User]:
        """Utilizatorii cu identificatorii dați, după id."""
        if not user_ids:
            return {}
        users = self.session.scalars(select(User).where(User.id.in_(user_ids))).all()
        return {user.id: user for user in users}
