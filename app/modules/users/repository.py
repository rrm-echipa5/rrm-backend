from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import RowMapping, Select, func, or_, select, text, update
from sqlalchemy.orm import InstrumentedAttribute, Session

from app.modules.auth.models import RefreshToken
from app.modules.notifications.models import Notification
from app.modules.projects.models import Team, TeamMember
from app.modules.reservations.models import Reservation, ReservationStatus
from app.modules.resources.models import Resource
from app.modules.users.models import Role, User

SORT_COLUMNS: dict[str, InstrumentedAttribute[Any]] = {
    "id": User.id,
    "name": User.name,
    "email": User.email,
    "role": User.role,
    "createdAt": User.created_at,
}


@dataclass(frozen=True)
class UserFilter:
    """Filtrele din `GET /users`, deja validate."""

    query: str | None = None
    roles: tuple[Role, ...] = ()
    active: bool | None = None
    sort_field: str = "name"
    descending: bool = False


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

    def _filtered(self, user_filter: UserFilter) -> Select[User]:
        statement = select(User)
        if user_filter.query:
            pattern = f"%{user_filter.query.lower()}%"
            statement = statement.where(
                or_(func.lower(User.name).like(pattern), func.lower(User.email).like(pattern))
            )
        if user_filter.roles:
            statement = statement.where(User.role.in_([role.value for role in user_filter.roles]))
        if user_filter.active is not None:
            statement = statement.where(User.is_active.is_(user_filter.active))
        return statement

    def list_users(self, user_filter: UserFilter, page: int, size: int) -> Sequence[User]:
        """O pagină de utilizatori, ordonată după câmpul cerut (apoi după id)."""
        column = SORT_COLUMNS[user_filter.sort_field]
        order = column.desc() if user_filter.descending else column.asc()
        return self.session.scalars(
            self._filtered(user_filter).order_by(order, User.id).offset(page * size).limit(size)
        ).all()

    def count_users(self, user_filter: UserFilter) -> int:
        """Numărul de utilizatori care respectă filtrele."""
        statement = select(func.count()).select_from(self._filtered(user_filter).subquery())
        return self.session.scalar(statement) or 0

    def teams_by_member(self, user_ids: Sequence[int]) -> dict[int, list[Team]]:
        """Echipele fiecărui utilizator dat, ordonate după nume."""
        teams: dict[int, list[Team]] = {user_id: [] for user_id in user_ids}
        if not user_ids:
            return teams
        rows = self.session.execute(
            select(TeamMember.user_id, Team)
            .join(Team, Team.id == TeamMember.team_id)
            .where(TeamMember.user_id.in_(user_ids))
            .order_by(Team.name, Team.id)
        ).all()
        for user_id, team in rows:
            teams[user_id].append(team)
        return teams

    def get_user(self, user_id: int) -> User | None:
        """Utilizatorul cu id-ul dat, sau `None`."""
        return self.session.get(User, user_id)

    def lock_user(self, user_id: int) -> User | None:
        """Utilizatorul cu id-ul dat, blocat până la sfârșitul tranzacției."""
        return self.session.scalars(
            select(User).where(User.id == user_id).with_for_update()
        ).one_or_none()

    def email_taken(self, email: str, except_user_id: int | None = None) -> bool:
        """Dacă e-mailul e folosit de alt cont, indiferent de majuscule."""
        statement = select(User.id).where(func.lower(User.email) == email.lower())
        if except_user_id is not None:
            statement = statement.where(User.id != except_user_id)
        return self.session.scalar(statement.limit(1)) is not None

    def has_responsibilities(self, user_id: int) -> bool:
        """Dacă utilizatorul coordonează o echipă sau administrează resurse din catalog."""
        coordinates = select(Team.id).where(Team.coordinator_id == user_id).limit(1)
        administers = (
            select(Resource.id)
            .where(Resource.administrator_id == user_id, Resource.deleted_at.is_(None))
            .limit(1)
        )
        return (
            self.session.scalar(coordinates) is not None
            or self.session.scalar(administers) is not None
        )

    def count_active_system_admins(self) -> int:
        """Numărul administratorilor de sistem activi, blocați până la sfârșitul tranzacției."""
        ids = self.session.scalars(
            select(User.id)
            .where(User.role == Role.SYSTEM_ADMIN.value, User.is_active.is_(True))
            .with_for_update()
        ).all()
        return len(ids)

    def add_user(self, user: User) -> User:
        """Salvează un cont nou și îi completează id-ul și data creării."""
        self.session.add(user)
        self.session.flush()
        self.session.refresh(user)
        return user

    def revoke_sessions(self, user_id: int, at: datetime) -> None:
        """Închide toate sesiunile deschise ale utilizatorului."""
        self.session.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=at)
        )

    def lock_upcoming_reservations(self, user_id: int, now: datetime) -> Sequence[Reservation]:
        """Cererile și rezervările confirmate ale utilizatorului care n-au început încă.

        Rândurile rămân blocate până la commit, ca o aprobare simultană să nu le confirme.
        """
        statement = (
            select(Reservation)
            .where(
                Reservation.requester_id == user_id,
                Reservation.status.in_(
                    (
                        ReservationStatus.PENDING,
                        ReservationStatus.PENDING_ADMIN,
                        ReservationStatus.CONFIRMED,
                    )
                ),
                Reservation.start_at > now,
            )
            .order_by(Reservation.start_at)
            .with_for_update(of=Reservation)
        )
        return self.session.scalars(statement).all()

    def add_notifications(self, notifications: Sequence[Notification]) -> None:
        """Adaugă notificările din aplicație, salvate la commit."""
        self.session.add_all(notifications)

    def touch(self, user: User) -> None:
        """Salvează modificările contului și reîncarcă `updated_at`."""
        self.session.flush()
        self.session.refresh(user)

    def commit(self) -> None:
        """Confirmă tranzacția: fără commit, sesiunea se închide cu rollback."""
        self.session.commit()
