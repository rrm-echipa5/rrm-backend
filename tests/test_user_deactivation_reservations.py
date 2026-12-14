"""Dezactivarea unui cont anulează rezervările lui care n-au început (KAN-248)."""

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.users.service import DEACTIVATION_REASON
from tests.test_users_admin import ANA, ANDREI, ELENA, IOANA, USERS, account

RAMAN_ID = 12  # administrat de Mihai, flux COORDINATOR
SEM_ID = 7  # flux COORDINATOR_AND_ADMIN
PROJECT_ZNO = 2  # echipa 1, coordonată de Andrei
PENDING_1048 = 1048  # cererea Ioanei din 11.11.2026, deja începută

INSERT = text(
    """
    INSERT INTO reservations (resource_id, requester_id, project_id, start_at, end_at, purpose,
                              status, approval_flow, check_in_deadline)
    VALUES (:resource_id, :requester_id, :project_id, now() + make_interval(days => :days),
            now() + make_interval(days => :days, hours => 1), 'Test KAN-248', :status,
            'COORDINATOR', now() + make_interval(days => :days, mins => 15))
    RETURNING id
    """
)


def add(db_session: Session, status: str, days: int, resource_id: int = RAMAN_ID) -> int:
    reservation_id = db_session.scalar(
        INSERT,
        {
            "resource_id": resource_id,
            "requester_id": IOANA,
            "project_id": PROJECT_ZNO,
            "days": days,
            "status": status,
        },
    )
    assert reservation_id is not None
    return int(reservation_id)


def row(db_session: Session, reservation_id: int) -> Any:
    query = text("SELECT * FROM reservations WHERE id = :id")
    return db_session.execute(query, {"id": reservation_id}).mappings().one()


def test_deactivation_cancels_upcoming_reservations(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    pending = add(db_session, "PENDING", days=3)
    confirmed = add(db_session, "CONFIRMED", days=5)
    as_user(ELENA)

    response = client.put(f"{USERS}/{IOANA}", json=account(IOANA, isActive=False))

    assert response.status_code == 200
    for reservation_id in (pending, confirmed):
        saved = row(db_session, reservation_id)
        assert saved["status"] == "CANCELLED"
        assert saved["cancelled_by"] == ELENA
        assert saved["cancel_reason"] == DEACTIVATION_REASON


def test_started_reservations_are_left_to_the_jobs(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    as_user(ELENA)

    client.put(f"{USERS}/{IOANA}", json=account(IOANA, isActive=False))

    assert row(db_session, PENDING_1048)["status"] == "PENDING"


def test_the_waiting_approver_is_notified(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    pending = add(db_session, "PENDING", days=3)
    confirmed = add(db_session, "CONFIRMED", days=5)
    as_user(ELENA)

    client.put(f"{USERS}/{IOANA}", json=account(IOANA, isActive=False))

    notices = db_session.execute(
        text(
            """
            SELECT recipient_id, reservation_id, title, body FROM notifications
            WHERE reservation_id IN (:pending, :confirmed) AND type = 'RESERVATION_CANCELLED'
            """
        ),
        {"pending": pending, "confirmed": confirmed},
    ).all()
    assert [(notice[0], notice[1], notice[2]) for notice in notices] == [
        (ANDREI, pending, "Cerere anulată: Spectrometru Raman")
    ]
    assert notices[0][3].endswith("a fost anulată: contul solicitantului a fost dezactivat.")


def test_the_freed_slot_can_be_requested_again(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    pending = add(db_session, "PENDING", days=3)
    slot = row(db_session, pending)
    as_user(ELENA)
    client.put(f"{USERS}/{IOANA}", json=account(IOANA, isActive=False))
    as_user(ANA)

    response = client.post(
        "/api/reservations",
        json={
            "resourceId": RAMAN_ID,
            "projectId": PROJECT_ZNO,
            "start": slot["start_at"].isoformat(),
            "end": slot["end_at"].isoformat(),
            "purpose": "Spectre Raman.",
        },
    )

    assert response.status_code == 201, response.text
