from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import ColumnElement, RowMapping, Select, and_, func, or_, select, text

from app.modules.projects.models import Project, Team
from app.modules.reservations.models import Reservation, ReservationStatus
from app.modules.reservations.repository import SORTABLE_COLUMNS, ReservationRepository
from app.modules.reservations.schemas import ApprovalStage
from app.modules.resources.models import Resource

PROJECT_BUDGET_QUERY = text(
    """
    SELECT id, title, team_id, budget_hours, used_hours, remaining_hours
    FROM project_budgets
    WHERE id = :project_id
    """
)


@dataclass(frozen=True)
class ApprovalRequestFilter:
    """Filtrele și sortarea cererilor care așteaptă decizia unui aprobator.

    Fără `stage`, lista are ambele etape: cererile `PENDING` ale echipelor coordonate de
    aprobator și cererile `PENDING_ADMIN` ale resurselor administrate de el.
    """

    approver_id: int
    stage: ApprovalStage | None = None
    resource_id: int | None = None
    sort_field: str = "start"
    descending: bool = False


class ApprovalRepository(ReservationRepository):
    """Citește cererile în așteptare și datele verificărilor automate.

    Refolosește interogările rezervărilor (certificarea, apartenența la echipă, bugetul).
    """

    def find_pending_page(
        self, request_filter: ApprovalRequestFilter, page: int, size: int
    ) -> tuple[Sequence[Reservation], int]:
        """Întoarce o pagină de cereri în așteptare și numărul total al celor filtrate."""
        statement = self._pending(request_filter)
        total = self._session.scalar(select(func.count()).select_from(statement.subquery())) or 0
        column = SORTABLE_COLUMNS[request_filter.sort_field]
        if request_filter.descending:
            order = (column.desc(), Reservation.id.desc())
        else:
            order = (column.asc(), Reservation.id.asc())
        items = self._session.scalars(
            statement.order_by(*order).offset(page * size).limit(size)
        ).all()
        return items, total

    def lock_project(self, project_id: int) -> None:
        """Blochează rândul proiectului până la commit.

        Două aprobări pe cereri diferite ale aceluiași proiect verifică astfel bugetul pe rând.
        """
        self._session.execute(select(Project.id).where(Project.id == project_id).with_for_update())

    def commit(self) -> None:
        """Salvează modificările."""
        self._session.commit()

    def rollback(self) -> None:
        """Anulează modificările și eliberează blocările tranzacției."""
        self._session.rollback()

    def project_budget(self, project_id: int) -> RowMapping | None:
        """Rândul proiectului din vederea `project_budgets`, sau `None`."""
        return (
            self._session.execute(PROJECT_BUDGET_QUERY, {"project_id": project_id})
            .mappings()
            .first()
        )

    @staticmethod
    def _pending(request_filter: ApprovalRequestFilter) -> Select[Reservation]:
        approver_id = request_filter.approver_id
        stages: list[ColumnElement[bool]] = []
        if request_filter.stage in (None, ApprovalStage.COORDINATOR):
            stages.append(
                and_(
                    Reservation.status == ReservationStatus.PENDING,
                    Team.coordinator_id == approver_id,
                )
            )
        if request_filter.stage in (None, ApprovalStage.RESOURCE_ADMIN):
            stages.append(
                and_(
                    Reservation.status == ReservationStatus.PENDING_ADMIN,
                    Resource.administrator_id == approver_id,
                )
            )
        statement = (
            select(Reservation)
            .join(Project, Project.id == Reservation.project_id)
            .join(Team, Team.id == Project.team_id)
            .join(Resource, Resource.id == Reservation.resource_id)
            .where(or_(*stages))
        )
        if request_filter.resource_id is not None:
            statement = statement.where(Reservation.resource_id == request_filter.resource_id)
        return statement
