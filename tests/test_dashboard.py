"""Teste pentru rezumatul paginii de start, `GET /users/me/dashboard` (KAN-226).

Momentul cererii e fixat la luni, 9.11.2026, 10:00 (ora României), ca numerele să nu depindă
de ceas. În datele de test, săptămâna 9-15 noiembrie are rezervările 1043 (CONFIRMED),
1048 (PENDING), 1042 (PENDING_ADMIN), 1046 (CONFIRMED) și 1045 (REJECTED).
"""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.main import app
from app.modules.dashboard.router import get_now

URL = "/api/users/me/dashboard"
ELENA, ANDREI, ANA, MIHAI = 1, 2, 3, 4
NOW = datetime(2026, 11, 9, 8, 0, tzinfo=UTC)  # 10:00 la București

INSERT_CONFIRMED = text(
    """
    INSERT INTO reservations (resource_id, requester_id, project_id, start_at, end_at, purpose,
                              status, approval_flow, check_in_deadline)
    VALUES (11, :requester_id, 1, :start, :start + interval '1 hour', 'Test dashboard',
            'CONFIRMED', 'AUTO', :start + interval '15 minutes')
    RETURNING id
    """
)


@pytest.fixture
def at() -> Iterator[Callable[[datetime], None]]:
    """Fixează momentul cererii (implicit `NOW`)."""

    def set_now(moment: datetime) -> None:
        app.dependency_overrides[get_now] = lambda: moment

    set_now(NOW)
    yield set_now
    app.dependency_overrides.pop(get_now, None)


def dashboard(client: TestClient) -> dict[str, Any]:
    response = client.get(URL)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def add_confirmed(db_session: Session, requester_id: int, start: str) -> int:
    reservation_id = db_session.scalar(
        INSERT_CONFIRMED, {"requester_id": requester_id, "start": datetime.fromisoformat(start)}
    )
    assert reservation_id is not None
    return int(reservation_id)


# Secțiunile fiecărui rol -----------------------------------------------------------------------


def test_student_gets_only_her_activity(
    client: TestClient, as_user: Callable[[int], None], at: Any
) -> None:
    as_user(ANA)

    body = dashboard(client)

    assert body["role"] == "STUDENT"
    assert body["approvals"] is None
    assert body["system"] is None
    mine = body["myActivity"]
    assert mine["upcomingReservations"] == []
    assert mine["pendingRequests"] == 1  # 1042, PENDING_ADMIN
    assert {project["id"]: project["remainingHours"] for project in mine["projects"]} == {
        1: 116.0,
        2: 60.0,
    }
    # O notificare in-app necitită; cea prin e-mail nu se numără.
    assert body["unreadNotifications"] == 1


def test_coordinator_gets_his_activity_and_approvals(
    client: TestClient, as_user: Callable[[int], None], at: Any
) -> None:
    as_user(ANDREI)

    body = dashboard(client)

    assert body["role"] == "RESEARCHER"
    assert body["system"] is None
    assert [item["id"] for item in body["myActivity"]["upcomingReservations"]] == [1046]
    assert body["myActivity"]["pendingRequests"] == 0
    # 1048 e PENDING pe un proiect al echipei lui; 1042 așteaptă administratorul, nu pe el.
    assert body["approvals"] == {"awaitingMyDecision": 1, "resourcesInMaintenance": []}
    assert body["unreadNotifications"] == 2


def test_resource_admin_gets_approvals_and_his_resources_in_maintenance(
    client: TestClient, db_session: Session, at: Any
) -> None:
    db_session.execute(text("UPDATE resources SET status = 'MAINTENANCE' WHERE id IN (9, 10)"))

    body = dashboard(client)  # Mihai Ionescu

    assert body["role"] == "RESOURCE_ADMIN"
    assert body["myActivity"] is None
    assert body["system"] is None
    # 1042 așteaptă avizul lui; resursa 10 e în mentenanță, dar o administrează Vlad.
    assert body["approvals"] == {
        "awaitingMyDecision": 1,
        "resourcesInMaintenance": [{"id": 9, "name": "Microscop electronic TEM"}],
    }
    assert body["unreadNotifications"] == 1


def test_system_admin_gets_only_the_overview(
    client: TestClient, as_user: Callable[[int], None], at: Any
) -> None:
    as_user(ELENA)

    body = dashboard(client)

    assert body["role"] == "SYSTEM_ADMIN"
    assert body["myActivity"] is None
    assert body["approvals"] is None
    assert body["system"] == {
        "activeUsers": 7,
        "resourcesByStatus": {"active": 5, "maintenance": 0, "faulty": 0},
        # 1043, 1048, 1042 și 1046; 1045 a fost respinsă.
        "reservationsThisWeek": 4,
    }
    assert body["unreadNotifications"] == 0


def test_researcher_without_a_team_to_coordinate_has_no_approvals(
    client: TestClient, db_session: Session, as_user: Callable[[int], None], at: Any
) -> None:
    db_session.execute(text("UPDATE teams SET coordinator_id = 6 WHERE id = 1"))
    as_user(ANDREI)

    body = dashboard(client)

    assert body["approvals"] is None
    assert body["myActivity"] is not None


# Numerele --------------------------------------------------------------------------------------


def test_upcoming_are_the_next_five_confirmed_in_start_order(
    client: TestClient, db_session: Session, as_user: Callable[[int], None], at: Any
) -> None:
    ended = add_confirmed(db_session, ANA, "2026-11-08 09:00+02:00")
    ongoing = add_confirmed(db_session, ANA, "2026-11-09 09:30+02:00")  # se termină la 10:30
    later = [add_confirmed(db_session, ANA, f"2026-11-{day} 09:00+02:00") for day in (20, 17)]
    soon = [add_confirmed(db_session, ANA, f"2026-11-{day} 09:00+02:00") for day in (16, 10, 18)]
    as_user(ANA)

    upcoming = dashboard(client)["myActivity"]["upcomingReservations"]

    assert [item["id"] for item in upcoming] == [ongoing, soon[1], soon[0], later[1], soon[2]]
    assert ended not in [item["id"] for item in upcoming]
    assert upcoming[0]["status"] == "CONFIRMED"


def test_pending_requests_count_both_stages(
    client: TestClient, db_session: Session, as_user: Callable[[int], None], at: Any
) -> None:
    db_session.execute(text("UPDATE reservations SET requester_id = 3 WHERE id = 1048"))
    as_user(ANA)

    assert dashboard(client)["myActivity"]["pendingRequests"] == 2  # 1042 și 1048


def test_read_notifications_are_not_counted(
    client: TestClient, db_session: Session, as_user: Callable[[int], None], at: Any
) -> None:
    db_session.execute(
        text(
            "UPDATE notifications SET read_at = now()"
            " WHERE recipient_id = 2 AND type = 'APPROVAL_REQUIRED'"
        )
    )
    as_user(ANDREI)

    assert dashboard(client)["unreadNotifications"] == 1


def test_overview_follows_users_and_resources(
    client: TestClient, db_session: Session, as_user: Callable[[int], None], at: Any
) -> None:
    db_session.execute(text("UPDATE users SET is_active = false WHERE id = 5"))
    db_session.execute(text("UPDATE resources SET status = 'MAINTENANCE' WHERE id = 7"))
    db_session.execute(text("UPDATE resources SET status = 'FAULTY' WHERE id IN (9, 10)"))
    db_session.execute(text("UPDATE resources SET deleted_at = now() WHERE id = 11"))
    as_user(ELENA)

    system = dashboard(client)["system"]

    assert system["activeUsers"] == 6
    assert system["resourcesByStatus"] == {"active": 1, "maintenance": 1, "faulty": 2}


def test_week_follows_romanian_time(
    client: TestClient, as_user: Callable[[int], None], at: Callable[[datetime], None]
) -> None:
    as_user(ELENA)

    # Duminică 15.11, 23:30 la București: încă săptămâna 9-15.
    at(datetime(2026, 11, 15, 21, 30, tzinfo=UTC))
    assert dashboard(client)["system"]["reservationsThisWeek"] == 4

    # Luni 16.11, 00:30 la București (duminică 22:30 UTC): săptămâna nouă are doar 1044, anulată.
    at(datetime(2026, 11, 15, 22, 30, tzinfo=UTC))
    assert dashboard(client)["system"]["reservationsThisWeek"] == 0


def test_week_starts_on_monday_at_midnight(
    client: TestClient, db_session: Session, as_user: Callable[[int], None], at: Any
) -> None:
    add_confirmed(db_session, ANA, "2026-11-09 00:00+02:00")  # luni, la miezul nopții
    add_confirmed(db_session, ANA, "2026-11-08 23:00+02:00")  # duminica dinainte
    add_confirmed(db_session, ANA, "2026-11-16 00:00+02:00")  # luni, săptămâna următoare
    as_user(ELENA)

    assert dashboard(client)["system"]["reservationsThisWeek"] == 5


def test_dashboard_needs_a_valid_token(real_auth: TestClient) -> None:
    response = real_auth.get(URL)

    assert response.status_code == 401
