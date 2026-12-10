import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.db.session import get_engine
from app.modules.reservations.repository import ReservationRepository
from app.modules.reservations.schemas import ReservationCreateRequest
from app.modules.reservations.service import ReservationService

STUDENT_ANA = 3  # certificată pe SEM (nivel 2) și Raman (nivel 1) până la 2027-10-31
ADMIN_MIHAI = 4
SEM_ID = 7  # categoria 1, 30-240 min, pauză 15 min
TEM_ID = 9  # categoria 1, 60-240 min, pauză 30 min
RAMAN_ID = 12  # singura resursă din categoria 4, 30-120 min, pauză 10 min
PROJECT_NANO = 1
UNKNOWN_ID = 999_999

DAY = "2027-04-14"
URL = "/api/reservations/alternative-slots"
CONCURRENCY_MARKER = "Test KAN-74: cereri simultane"

INSERT_RESERVATION = text(
    """
    INSERT INTO reservations (resource_id, requester_id, project_id, start_at, end_at, purpose,
                              status, approval_flow, check_in_deadline)
    VALUES (:resource_id, 5, 2, :start, :end, :purpose, 'PENDING', 'COORDINATOR',
            CAST(:start AS timestamptz) + interval '5 minutes')
    """
)


def at(time_of_day: str, day: str = DAY) -> str:
    return f"{day}T{time_of_day}:00+03:00"


def add_reservation(
    session: Session,
    start: str,
    end: str,
    resource_id: int = RAMAN_ID,
    purpose: str = "Rezervare existentă",
) -> None:
    session.execute(
        INSERT_RESERVATION,
        {"resource_id": resource_id, "start": start, "end": end, "purpose": purpose},
    )


def starts(slots: list[dict[str, Any]]) -> list[datetime]:
    return [datetime.fromisoformat(slot["start"]) for slot in slots]


def get_slots(
    client: TestClient, resource_id: int, start: str, end: str, **params: str | int | bool
) -> Any:
    query: dict[str, str | int | bool] = {"resourceId": resource_id, "start": start, "end": end}
    return client.get(URL, params=query | params)


def test_occupied_interval_returns_409_with_the_nearest_free_slots(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    add_reservation(db_session, at("14:00"), at("15:00"))
    as_user(STUDENT_ANA)

    response = client.post(
        "/api/reservations",
        json={
            "resourceId": RAMAN_ID,
            "projectId": PROJECT_NANO,
            "start": at("14:00"),
            "end": at("15:00"),
            "purpose": "Spectre Raman.",
        },
    )

    assert response.status_code == 409
    problem = response.json()
    assert problem["code"] == "SLOT_UNAVAILABLE"
    slots = problem["alternativeSlots"]
    assert starts(slots) == [
        datetime.fromisoformat(at(value))
        for value in ("12:45", "15:15", "12:30", "15:30", "12:15")
    ]
    assert slots[0] == {
        "resource": {"id": RAMAN_ID, "name": "Spectrometru Raman"},
        "start": slots[0]["start"],
        "end": slots[0]["end"],
        "sameResource": True,
    }
    assert datetime.fromisoformat(slots[0]["end"]) == datetime.fromisoformat(at("13:45"))


def test_slots_avoid_maintenance_without_the_break(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    db_session.execute(
        text(
            """
            INSERT INTO maintenance_blocks (resource_id, work_type, start_at, end_at, reason,
                                            status, created_by)
            VALUES (12, 'MAINTENANCE', :start, :end, 'Test', 'SCHEDULED', 4)
            """
        ),
        {"start": at("14:00"), "end": at("18:00")},
    )
    as_user(STUDENT_ANA)

    response = get_slots(client, RAMAN_ID, at("15:00"), at("16:00"), limit=2)

    assert response.status_code == 200
    assert starts(response.json()) == [
        datetime.fromisoformat(at("13:00")),
        datetime.fromisoformat(at("12:45")),
    ]


def test_similar_resources_come_first_when_closer(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    add_reservation(db_session, at("10:00"), at("12:00"), resource_id=SEM_ID)
    db_session.execute(
        text(
            "INSERT INTO certifications (user_id, resource_id, level, granted_by)"
            " VALUES (3, 9, 3, 4)"
        )
    )
    as_user(STUDENT_ANA)

    similar = get_slots(client, SEM_ID, at("10:00"), at("12:00")).json()
    same_only = get_slots(client, SEM_ID, at("10:00"), at("12:00"), includeSimilar=False).json()

    assert similar[0]["resource"]["id"] == TEM_ID
    assert similar[0]["sameResource"] is False
    assert starts(similar)[0] == datetime.fromisoformat(at("10:00"))
    assert [slot["resource"]["id"] for slot in similar] == [TEM_ID, SEM_ID] * 2 + [TEM_ID]
    assert starts(similar)[1] == datetime.fromisoformat(at("07:45"))
    assert {slot["resource"]["id"] for slot in same_only} == {SEM_ID}
    assert len(same_only) == 5


def test_similar_resources_without_the_requester_certification_are_skipped(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    add_reservation(db_session, at("10:00"), at("12:00"), resource_id=SEM_ID)
    as_user(STUDENT_ANA)

    slots = get_slots(client, SEM_ID, at("10:00"), at("12:00")).json()

    assert {slot["resource"]["id"] for slot in slots} == {SEM_ID}


def test_similar_resources_outside_their_duration_limits_are_skipped(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    add_reservation(db_session, at("10:00"), at("10:30"), resource_id=SEM_ID)
    db_session.execute(
        text(
            "INSERT INTO certifications (user_id, resource_id, level, granted_by)"
            " VALUES (3, 9, 3, 4)"
        )
    )
    as_user(STUDENT_ANA)

    slots = get_slots(client, SEM_ID, at("10:00"), at("10:30")).json()

    assert {slot["resource"]["id"] for slot in slots} == {SEM_ID}


def test_limit_caps_the_number_of_slots(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)

    slots = get_slots(client, RAMAN_ID, at("10:00"), at("11:00"), limit=2).json()

    assert starts(slots) == [
        datetime.fromisoformat(at("10:00")),
        datetime.fromisoformat(at("09:45")),
    ]


def test_no_slots_in_the_past_or_on_an_inactive_resource(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)
    past = get_slots(client, RAMAN_ID, at("10:00", "2020-01-10"), at("11:00", "2020-01-10"))
    db_session.execute(text("UPDATE resources SET status = 'MAINTENANCE' WHERE id = 12"))
    inactive = get_slots(client, RAMAN_ID, at("10:00"), at("11:00"))

    assert past.json() == []
    assert inactive.status_code == 200
    assert inactive.json() == []


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({"resourceId": RAMAN_ID, "start": at("11:00"), "end": at("10:00")}, 400),
        ({"resourceId": RAMAN_ID, "start": at("10:00"), "end": at("11:00"), "limit": 21}, 400),
        ({"start": at("10:00"), "end": at("11:00")}, 400),
        ({"resourceId": UNKNOWN_ID, "start": at("10:00"), "end": at("11:00")}, 404),
    ],
)
def test_invalid_requests(
    client: TestClient, as_user: Callable[[int], None], params: dict[str, Any], status: int
) -> None:
    as_user(STUDENT_ANA)

    assert client.get(URL, params=params).status_code == status


def test_roles_without_reservations_are_forbidden(client: TestClient) -> None:
    response = get_slots(client, RAMAN_ID, at("10:00"), at("11:00"))

    assert response.status_code == 403
    assert response.json()["code"] == "ACCESS_DENIED"


# --- Cereri simultane, pe conexiuni separate (datele se salvează și se șterg la final) ------


@pytest.fixture
def committed_cleanup() -> Iterator[None]:
    yield
    with get_engine().begin() as connection:
        connection.execute(
            text("DELETE FROM reservations WHERE purpose = :purpose"),
            {"purpose": CONCURRENCY_MARKER},
        )


def request_for(start: str, end: str) -> ReservationCreateRequest:
    return ReservationCreateRequest(
        resource_id=RAMAN_ID,
        project_id=PROJECT_NANO,
        start=datetime.fromisoformat(start),
        end=datetime.fromisoformat(end),
        purpose=CONCURRENCY_MARKER,
    )


def create_in_own_session(
    request: ReservationCreateRequest, results: list[Any], barrier: threading.Barrier | None = None
) -> None:
    with Session(get_engine(), expire_on_commit=False) as session:
        service = ReservationService(ReservationRepository(session), STUDENT_ANA)
        if barrier is not None:
            barrier.wait(timeout=10)
        try:
            results.append(service.create_reservation(request))
        except ApiError as error:
            session.rollback()
            results.append(error)


@pytest.mark.usefixtures("committed_cleanup")
def test_two_simultaneous_requests_create_one_reservation() -> None:
    request = request_for(at("14:00", "2027-05-12"), at("15:00", "2027-05-12"))
    results: list[Any] = []
    barrier = threading.Barrier(2)
    threads = [
        threading.Thread(target=create_in_own_session, args=(request, results, barrier))
        for _ in range(2)
    ]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    errors = [result for result in results if isinstance(result, ApiError)]
    created = [result for result in results if not isinstance(result, ApiError)]
    assert len(created) == 1
    assert len(errors) == 1
    assert errors[0].code == "SLOT_UNAVAILABLE"
    assert errors[0].extra["alternativeSlots"]


@pytest.mark.usefixtures("committed_cleanup")
def test_request_waits_for_the_resource_lock_and_sees_the_break() -> None:
    results: list[Any] = []
    with Session(get_engine()) as holder:
        holder.execute(text("SELECT id FROM resources WHERE id = 12 FOR UPDATE"))
        thread = threading.Thread(
            target=create_in_own_session,
            args=(request_for(at("14:00", "2027-05-13"), at("15:00", "2027-05-13")), results),
        )
        thread.start()
        time.sleep(0.5)
        assert thread.is_alive()
        add_reservation(
            holder,
            at("15:05", "2027-05-13"),
            at("16:00", "2027-05-13"),
            purpose=CONCURRENCY_MARKER,
        )
        holder.commit()
    thread.join(timeout=20)

    assert len(results) == 1
    assert isinstance(results[0], ApiError)
    assert results[0].code == "BREAK_NOT_RESPECTED"
