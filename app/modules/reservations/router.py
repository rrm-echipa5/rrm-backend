from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from pydantic import AwareDatetime, Field
from sqlalchemy.orm import Session

from app.core.errors import PROBLEM_MEDIA_TYPE, FieldError, Problem, ValidationFailedError
from app.db.session import get_session
from app.modules.auth.dependencies import CurrentUser
from app.modules.notifications.service import NotificationService, get_notification_service
from app.modules.reservations.models import ReservationStatus
from app.modules.reservations.repository import ReservationFilter, ReservationRepository
from app.modules.reservations.schemas import (
    AlternativeSlot,
    CancelReservationRequest,
    CheckInRequest,
    LabCalendar,
    ReservationCreateRequest,
    ReservationOut,
    ReservationSummaryPage,
    ResourceCalendar,
)
from app.modules.reservations.service import ReservationService
from app.modules.resources.router import PROBLEM_RESPONSES
from app.modules.settings.store import SettingsStore

router = APIRouter(tags=["Rezervări"])

ReservationId = Annotated[int, Path(ge=1, description="Identificatorul rezervării.")]
ResourceId = Annotated[int, Path(ge=1, description="Identificatorul resursei.")]

# Setarea cu cel mai lung interval al calendarului (`GET /resources/{id}/calendar`).
MAX_RANGE_SETTING = "calendar.maxRangeDays"


def get_reservation_service(
    session: Annotated[Session, Depends(get_session)],
    user: CurrentUser,
    notifications: Annotated[NotificationService, Depends(get_notification_service)],
) -> ReservationService:
    """Serviciul de rezervări pentru utilizatorul autentificat (fără token valid: 401)."""
    return ReservationService(ReservationRepository(session), user.id, notifications)


Service = Annotated[ReservationService, Depends(get_reservation_service)]


@router.get("/users/me/reservations", responses=PROBLEM_RESPONSES)
def list_my_reservations(  # noqa: PLR0913 - parametrii de filtrare din rrm-api.yaml
    service: Service,
    statuses: Annotated[list[ReservationStatus] | None, Query(alias="status")] = None,
    from_: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    to: Annotated[AwareDatetime | None, Query()] = None,
    page: Annotated[int, Query(ge=0)] = 0,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    sort: Annotated[
        str, Query(pattern=r"^(id|start|end|status|createdAt)(,(asc|desc))?$")
    ] = "start,desc",
) -> ReservationSummaryPage:
    """Rezervările utilizatorului curent, paginate, cu filtre pe status și interval.

    `status` se poate repeta; `from` păstrează rezervările care se termină după acel moment,
    iar `to` pe cele care încep înainte de el. Roluri: `STUDENT`, `RESEARCHER`.
    """
    if from_ is not None and to is not None and to <= from_:
        raise ValidationFailedError(
            [FieldError(field="to", message="Sfârșitul intervalului trebuie să fie după început.")]
        )
    sort_field, _, direction = sort.partition(",")
    reservation_filter = ReservationFilter(
        requester_id=service.current_user_id,
        statuses=tuple(statuses or ()),
        ends_after=from_,
        starts_before=to,
        sort_field=sort_field,
        descending=direction == "desc",
    )
    return service.list_my_reservations(reservation_filter, page, size)


class SlotConflictProblem(Problem):
    """Intervalul ocupat (`SlotConflictProblem`), cu sloturile alternative."""

    alternative_slots: list[dict[str, Any]] = Field(alias="alternativeSlots")


CREATE_RESPONSES: dict[int | str, dict[str, object]] = PROBLEM_RESPONSES | {
    status.HTTP_409_CONFLICT: {
        "model": SlotConflictProblem,
        "content": {PROBLEM_MEDIA_TYPE: {}},
        "description": "Intervalul e ocupat de o rezervare activă sau de o mentenanță.",
    },
    status.HTTP_422_UNPROCESSABLE_CONTENT: {
        "model": Problem,
        "content": {PROBLEM_MEDIA_TYPE: {}},
        "description": "Cererea încalcă o regulă a resursei sau bugetul proiectului.",
    },
}


@router.post("/reservations", status_code=status.HTTP_201_CREATED, responses=CREATE_RESPONSES)
def create_reservation(
    body: ReservationCreateRequest, service: Service, request: Request, response: Response
) -> ReservationOut:
    """Creează o cerere de rezervare, după regulile resursei și bugetul proiectului.

    Întoarce `CONFIRMED` pentru fluxul `AUTO` sau pentru coordonatorul echipei proiectului,
    altfel `PENDING`. Intervalul ocupat dă 409 `SLOT_UNAVAILABLE`, iar o regulă încălcată 422
    cu codul ei. Roluri: `STUDENT`, `RESEARCHER`.
    """
    if body.end <= body.start:
        raise ValidationFailedError(
            [
                FieldError(
                    field="end", message="Sfârșitul intervalului trebuie să fie după început."
                )
            ]
        )
    reservation = service.create_reservation(body)
    response.headers["Location"] = str(
        request.url_for("get_reservation", reservation_id=reservation.id)
    )
    return reservation


@router.get("/reservations/alternative-slots", responses=PROBLEM_RESPONSES)
def list_alternative_slots(
    service: Service,
    resource_id: Annotated[int, Query(alias="resourceId", ge=1)],
    start: Annotated[AwareDatetime, Query(description="Începutul intervalului cerut.")],
    end: Annotated[AwareDatetime, Query(description="Sfârșitul intervalului cerut.")],
    include_similar: Annotated[bool, Query(alias="includeSimilar")] = True,
    limit: Annotated[int, Query(ge=1, le=20)] = 5,
) -> list[AlternativeSlot]:
    """Sloturi libere de aceeași durată, cele mai apropiate de intervalul cerut.

    Pentru aceeași resursă și, cu `includeSimilar`, pentru resursele din aceeași categorie;
    aceleași sloturi apar în răspunsul 409 de la `POST /reservations`.
    Roluri: `STUDENT`, `RESEARCHER`.
    """
    if end <= start:
        raise ValidationFailedError(
            [
                FieldError(
                    field="end", message="Sfârșitul intervalului trebuie să fie după început."
                )
            ]
        )
    return service.list_alternative_slots(
        resource_id, start, end, include_similar=include_similar, limit=limit
    )


@router.get("/reservations/{reservation_id}", responses=PROBLEM_RESPONSES)
def get_reservation(reservation_id: ReservationId, service: Service) -> ReservationOut:
    """Detaliile rezervării, cu istoricul aprobărilor.

    Roluri: solicitantul, coordonatorul echipei proiectului, administratorul resursei,
    `SYSTEM_ADMIN`.
    """
    return service.get_reservation(reservation_id)


@router.post("/reservations/{reservation_id}/cancel", responses=PROBLEM_RESPONSES)
def cancel_reservation(
    reservation_id: ReservationId,
    service: Service,
    body: CancelReservationRequest | None = None,
) -> ReservationOut:
    """Anulează o cerere `PENDING` / `PENDING_ADMIN` sau o rezervare `CONFIRMED`.

    Motivul este opțional. Roluri: solicitantul, coordonatorul echipei proiectului.
    """
    return service.cancel_reservation(reservation_id, body.reason if body else None)


CHECK_IN_RESPONSES: dict[int | str, dict[str, object]] = PROBLEM_RESPONSES | {
    status.HTTP_422_UNPROCESSABLE_CONTENT: {
        "model": Problem,
        "content": {PROBLEM_MEDIA_TYPE: {}},
        "description": (
            "Check-in în afara intervalului permis (`CHECK_IN_TOO_EARLY`, `CHECK_IN_EXPIRED`) "
            "sau cu alt cod QR decât al resursei (`INVALID_QR_CODE`)."
        ),
    },
}


@router.post("/reservations/{reservation_id}/check-in", responses=CHECK_IN_RESPONSES)
def check_in(
    reservation_id: ReservationId, body: CheckInRequest, service: Service
) -> ReservationOut:
    """Check-in la rezervarea `CONFIRMED`, care devine `IN_PROGRESS`.

    Se face de la începutul intervalului până la `checkInDeadline`, din aplicație (`WEB`) sau cu
    codul QR de pe resursă (`QR`, cu `qrCode`). Fără check-in în termen, rezervarea devine
    `AUTO_CANCELLED`, iar intervalul și orele din buget se eliberează. Roluri: solicitantul.
    """
    return service.check_in(reservation_id, body.method, body.qr_code)


@router.post("/reservations/{reservation_id}/check-out", responses=PROBLEM_RESPONSES)
def check_out(reservation_id: ReservationId, service: Service) -> ReservationOut:
    """Check-out la rezervarea `IN_PROGRESS`, care devine `COMPLETED`.

    Restul intervalului se eliberează; la sfârșitul intervalului, check-out-ul se face automat.
    Roluri: solicitantul.
    """
    return service.check_out(reservation_id)


def check_calendar_range(start: datetime, end: datetime, session: Session) -> None:
    """Intervalul unui calendar: sfârșitul după început și cel mult `calendar.maxRangeDays` zile.

    Raises:
        ValidationFailedError: Intervalul e invalid sau prea lung (400 pe `end`).
    """
    if end <= start:
        raise ValidationFailedError(
            [
                FieldError(
                    field="end", message="Sfârșitul intervalului trebuie să fie după început."
                )
            ]
        )
    # Durata se măsoară pe ora locală trimisă de client, ca o lună cu schimbarea orei
    # (de exemplu octombrie, +03:00 -> +02:00) să încapă în cele 31 de zile.
    max_days = SettingsStore(session).positive_int(MAX_RANGE_SETTING)
    if end.replace(tzinfo=None) - start.replace(tzinfo=None) > timedelta(days=max_days):
        raise ValidationFailedError(
            [
                FieldError(
                    field="end", message=f"Intervalul poate avea cel mult {max_days} de zile."
                )
            ]
        )


@router.get("/resources/{resource_id}/calendar", responses=PROBLEM_RESPONSES)
def get_resource_calendar(
    resource_id: ResourceId,
    service: Service,
    start: Annotated[AwareDatetime, Query(description="Începutul intervalului (inclus).")],
    end: Annotated[AwareDatetime, Query(description="Sfârșitul intervalului (exclus).")],
    session: Annotated[Session, Depends(get_session)],
) -> ResourceCalendar:
    """Intervalele ocupate ale resursei între `start` și `end`, cu regulile de utilizare.

    Intervalele care nu apar sunt libere; intervalul cerut are cel mult `calendar.maxRangeDays`
    zile (31 implicit).
    Roluri: orice utilizator autentificat.
    """
    check_calendar_range(start, end, session)
    return service.get_calendar(resource_id, start, end)


@router.get("/calendar", responses=PROBLEM_RESPONSES)
def get_lab_calendar(
    service: Service,
    location: Annotated[
        str,
        Query(
            min_length=1,
            max_length=200,
            description="Începutul locației, de exemplu „Corp C” (fără majuscule obligatorii).",
        ),
    ],
    start: Annotated[AwareDatetime, Query(alias="from", description="Începutul (inclus).")],
    end: Annotated[AwareDatetime, Query(alias="to", description="Sfârșitul (exclus).")],
    session: Annotated[Session, Depends(get_session)],
    category_id: Annotated[int | None, Query(alias="categoryId", ge=1)] = None,
) -> LabCalendar:
    """Calendarul consolidat al resurselor dintr-un laborator, una lângă alta (KAN-224).

    Pentru fiecare resursă din locație (fără cele defecte), aceleași intervale ca
    `GET /resources/{resourceId}/calendar`. Intervalul are cel mult `calendar.maxRangeDays` zile.
    Roluri: orice utilizator autentificat.
    """
    if not location.strip():
        raise ValidationFailedError([FieldError(field="location", message="Alege locația.")])
    check_calendar_range(start, end, session)
    return service.get_lab_calendar(location.strip(), category_id, start, end)
