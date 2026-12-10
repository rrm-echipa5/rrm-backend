from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db.session import get_session
from app.modules.auth.dependencies import CurrentUser
from app.modules.dashboard.schemas import DashboardSummary
from app.modules.dashboard.service import DashboardService
from app.modules.resources.router import PROBLEM_RESPONSES

router = APIRouter(prefix="/users/me", tags=["Utilizatori"])


def get_now() -> datetime:
    """Momentul cererii; testele îl înlocuiesc ca să nu depindă de ceas."""
    return datetime.now(UTC)


@router.get("/dashboard", responses=PROBLEM_RESPONSES)
def get_dashboard(
    user: CurrentUser,
    session: Annotated[Session, Depends(get_session)],
    now: Annotated[datetime, Depends(get_now)],
) -> DashboardSummary:
    """Rezumatul pentru pagina de start, într-o singură cerere (KAN-226).

    Toți primesc `unreadNotifications`. `myActivity` (rezervările confirmate următoare, cererile
    în așteptare, proiectele) e doar pentru `STUDENT` și `RESEARCHER`; `approvals` pentru
    coordonatorii de echipă și `RESOURCE_ADMIN`; `system` doar pentru `SYSTEM_ADMIN`.
    Secțiunile celorlalte roluri sunt `null`. Rol: orice utilizator autentificat.
    """
    return DashboardService(session, user.id, now).summary()
