"""Cererile rămase în așteptare până la începutul intervalului (KAN-243)."""

from collections.abc import Callable
from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.reservations.jobs import EXPIRED_REQUEST_REASON, close_overdue_reservations
from tests.test_reservation_check_in import (
    COORDINATOR_ANDREI,
    STUDENT_ANA,
    add_reservation,
    row,
)

PENDING_1048 = 1048  # Ioana, Raman, 11.11.2026: decizia lui Andrei
SEM_ID = 7


def test_a_started_request_cannot_be_approved(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    as_user(COORDINATOR_ANDREI)

    response = client.post(f"/api/reservations/{PENDING_1048}/approve")

    assert response.status_code == 422
    assert response.json()["code"] == "INTERVAL_IN_PAST"
    assert row(db_session, PENDING_1048)["status"] == "PENDING"


def test_a_started_request_can_still_be_rejected(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    as_user(COORDINATOR_ANDREI)

    response = client.post(
        f"/api/reservations/{PENDING_1048}/reject", json={"reason": "Intervalul a trecut."}
    )

    assert response.status_code == 200
    assert row(db_session, PENDING_1048)["status"] == "REJECTED"


def test_the_job_expires_requests_still_pending_at_their_start(db_session: Session) -> None:
    started = add_reservation(db_session, "PENDING", start=-5)
    started_admin = add_reservation(
        db_session, "PENDING_ADMIN", start=-1, end=30, deadline=5, resource_id=SEM_ID
    )
    upcoming = add_reservation(db_session, "PENDING", start=120, end=180, deadline=135)

    close_overdue_reservations(db_session, datetime.now(UTC))

    for reservation_id in (started, started_admin):
        saved = row(db_session, reservation_id)
        assert saved["status"] == "AUTO_CANCELLED"
        assert saved["cancelled_at"] is not None
        assert saved["cancel_reason"] == EXPIRED_REQUEST_REASON
    assert row(db_session, upcoming)["status"] == "PENDING"
    assert row(db_session, PENDING_1048)["status"] == "AUTO_CANCELLED"
    notices = db_session.execute(
        text(
            """
            SELECT recipient_id, channel, title FROM notifications
            WHERE reservation_id = :id AND type = 'RESERVATION_AUTO_CANCELLED' ORDER BY channel
            """
        ),
        {"id": started},
    ).all()
    assert [tuple(notice) for notice in notices] == [
        (STUDENT_ANA, "EMAIL", "Cerere expirată: Spectrometru Raman"),
        (STUDENT_ANA, "IN_APP", "Cerere expirată: Spectrometru Raman"),
    ]


def test_expired_requests_leave_the_approvers_list(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    close_overdue_reservations(db_session, datetime.now(UTC))
    as_user(COORDINATOR_ANDREI)

    response = client.get("/api/approval-requests")

    assert response.status_code == 200
    assert PENDING_1048 not in [item["reservationId"] for item in response.json()["content"]]
