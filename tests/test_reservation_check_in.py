from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.reservations.jobs import AUTO_CANCEL_REASON, close_overdue_reservations

COORDINATOR_ANDREI = 2
STUDENT_ANA = 3
ADMIN_MIHAI = 4
RAMAN_ID = 12
RAMAN_QR_CODE = "RRM-R12-c45b18"
PROJECT_NANO = 1
UNKNOWN_ID = 999_999

# Rezervări în jurul momentului de acum: începutul, sfârșitul și termenul de check-in sunt
# date în minute față de now().
INSERT_RESERVATION = text(
    """
    INSERT INTO reservations (resource_id, requester_id, project_id, start_at, end_at, purpose,
                              status, approval_flow, check_in_deadline, check_in_at,
                              check_in_method, cancelled_at)
    VALUES (:resource_id, :requester_id, :project_id,
            now() + make_interval(mins => :start), now() + make_interval(mins => :end),
            'Test de check-in', :status, 'COORDINATOR', now() + make_interval(mins => :deadline),
            CASE WHEN :status = 'IN_PROGRESS' THEN now() + make_interval(mins => :start) END,
            CASE WHEN :status = 'IN_PROGRESS' THEN 'WEB' END,
            CASE WHEN :status = 'AUTO_CANCELLED' THEN now() END)
    RETURNING id
    """
)


def add_reservation(
    db_session: Session,
    status: str,
    *,
    start: int = -5,
    deadline: int = 10,
    end: int = 60,
    resource_id: int = RAMAN_ID,
) -> int:
    reservation_id = db_session.scalar(
        INSERT_RESERVATION,
        {
            "resource_id": resource_id,
            "requester_id": STUDENT_ANA,
            "project_id": PROJECT_NANO,
            "status": status,
            "start": start,
            "end": end,
            "deadline": deadline,
        },
    )
    assert reservation_id is not None
    db_session.commit()
    return int(reservation_id)


def row(db_session: Session, reservation_id: int) -> Any:
    query = text("SELECT * FROM reservations WHERE id = :id")
    return db_session.execute(query, {"id": reservation_id}).mappings().one()


def used_hours(db_session: Session) -> float:
    query = text("SELECT used_hours FROM project_budgets WHERE id = :id")
    return float(db_session.scalar(query, {"id": PROJECT_NANO}))


def check_in(client: TestClient, reservation_id: int, **body: Any) -> Any:
    return client.post(f"/api/reservations/{reservation_id}/check-in", json=body)


def check_out(client: TestClient, reservation_id: int) -> Any:
    return client.post(f"/api/reservations/{reservation_id}/check-out")


# --- Check-in ------------------------------------------------------------------------------


def test_requester_checks_in_from_the_web(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_reservation(db_session, "CONFIRMED")
    as_user(STUDENT_ANA)
    response = check_in(client, reservation_id, method="WEB")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "IN_PROGRESS"
    assert body["checkInAt"] is not None
    assert row(db_session, reservation_id)["check_in_method"] == "WEB"


def test_requester_checks_in_with_the_qr_code_of_the_resource(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_reservation(db_session, "CONFIRMED")
    as_user(STUDENT_ANA)
    response = check_in(client, reservation_id, method="QR", qrCode=RAMAN_QR_CODE)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "IN_PROGRESS"
    assert row(db_session, reservation_id)["check_in_method"] == "QR"


def test_qr_code_of_another_resource_is_refused(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_reservation(db_session, "CONFIRMED")
    as_user(STUDENT_ANA)
    response = check_in(client, reservation_id, method="QR", qrCode="RRM-R7-6f1c2a")
    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_QR_CODE"
    assert row(db_session, reservation_id)["status"] == "CONFIRMED"


@pytest.mark.parametrize("qr_code", [None, "", "   "])
def test_qr_method_needs_a_code(
    client: TestClient,
    db_session: Session,
    as_user: Callable[[int], None],
    qr_code: str | None,
) -> None:
    reservation_id = add_reservation(db_session, "CONFIRMED")
    as_user(STUDENT_ANA)
    response = check_in(client, reservation_id, method="QR", qrCode=qr_code)
    assert response.status_code == 400
    assert [error["field"] for error in response.json()["errors"]] == ["qrCode"]


def test_check_in_before_the_start_is_too_early(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_reservation(db_session, "CONFIRMED", start=30, deadline=45, end=90)
    as_user(STUDENT_ANA)
    response = check_in(client, reservation_id, method="WEB")
    assert response.status_code == 422
    assert response.json()["code"] == "CHECK_IN_TOO_EARLY"


def test_check_in_after_the_deadline_has_expired(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_reservation(db_session, "CONFIRMED", start=-30, deadline=-15, end=30)
    as_user(STUDENT_ANA)
    response = check_in(client, reservation_id, method="WEB")
    assert response.status_code == 422
    assert response.json()["code"] == "CHECK_IN_EXPIRED"
    assert row(db_session, reservation_id)["status"] == "CONFIRMED"


@pytest.mark.parametrize("status", ["PENDING", "IN_PROGRESS", "AUTO_CANCELLED"])
def test_check_in_needs_a_confirmed_reservation(
    client: TestClient, db_session: Session, as_user: Callable[[int], None], status: str
) -> None:
    reservation_id = add_reservation(db_session, status)
    as_user(STUDENT_ANA)
    response = check_in(client, reservation_id, method="WEB")
    assert response.status_code == 409
    assert response.json()["code"] == "INVALID_STATE"


@pytest.mark.parametrize("user_id", [COORDINATOR_ANDREI, ADMIN_MIHAI])
def test_only_the_requester_checks_in(
    client: TestClient, db_session: Session, as_user: Callable[[int], None], user_id: int
) -> None:
    reservation_id = add_reservation(db_session, "CONFIRMED")
    as_user(user_id)
    response = check_in(client, reservation_id, method="WEB")
    assert response.status_code == 403
    assert row(db_session, reservation_id)["status"] == "CONFIRMED"


def test_check_in_unknown_reservation_returns_404(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)
    assert check_in(client, UNKNOWN_ID, method="WEB").status_code == 404


# --- Check-out -----------------------------------------------------------------------------


def test_requester_checks_out_and_frees_the_rest_of_the_interval(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_reservation(db_session, "IN_PROGRESS", start=-30, deadline=-15, end=30)
    as_user(STUDENT_ANA)
    response = check_out(client, reservation_id)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "COMPLETED"
    saved = row(db_session, reservation_id)
    assert saved["check_out_at"] is not None
    assert saved["check_out_at"] < saved["end_at"]
    add_reservation(db_session, "CONFIRMED", start=10, deadline=25, end=25)


def test_check_out_needs_a_reservation_in_progress(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_reservation(db_session, "CONFIRMED")
    as_user(STUDENT_ANA)
    response = check_out(client, reservation_id)
    assert response.status_code == 409
    assert response.json()["code"] == "INVALID_STATE"


def test_only_the_requester_checks_out(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_reservation(db_session, "IN_PROGRESS", start=-30, deadline=-15, end=30)
    as_user(COORDINATOR_ANDREI)
    assert check_out(client, reservation_id).status_code == 403
    assert row(db_session, reservation_id)["status"] == "IN_PROGRESS"


# --- Jobul ---------------------------------------------------------------------------------


def test_job_auto_cancels_a_reservation_without_check_in(db_session: Session) -> None:
    reservation_id = add_reservation(db_session, "CONFIRMED", start=-30, deadline=-15, end=30)
    # Rezervările confirmate din datele de test au și ele termenul trecut; încheiate, rămân în
    # buget, iar diferența de ore este doar a rezervării noi.
    db_session.execute(
        text(
            "UPDATE reservations SET status = 'COMPLETED' WHERE status = 'CONFIRMED' AND id <> :id"
        ),
        {"id": reservation_id},
    )
    hours_before = used_hours(db_session)
    close_overdue_reservations(db_session, datetime.now(UTC))
    saved = row(db_session, reservation_id)
    assert saved["status"] == "AUTO_CANCELLED"
    assert saved["cancelled_at"] is not None
    assert saved["cancelled_by"] is None
    assert saved["cancel_reason"] == AUTO_CANCEL_REASON
    assert used_hours(db_session) == pytest.approx(hours_before - 1)
    query = text(
        """
        SELECT recipient_id, channel FROM notifications
        WHERE reservation_id = :id AND type = 'RESERVATION_AUTO_CANCELLED' ORDER BY channel
        """
    )
    notices = db_session.execute(query, {"id": reservation_id}).all()
    assert [tuple(notice) for notice in notices] == [
        (STUDENT_ANA, "EMAIL"),
        (STUDENT_ANA, "IN_APP"),
    ]


def test_job_keeps_reservations_still_within_the_check_in_deadline(db_session: Session) -> None:
    reservation_id = add_reservation(db_session, "CONFIRMED", start=-5, deadline=10, end=60)
    close_overdue_reservations(db_session, datetime.now(UTC))
    assert row(db_session, reservation_id)["status"] == "CONFIRMED"


def test_job_completes_ended_reservations_at_their_end(db_session: Session) -> None:
    ended = add_reservation(db_session, "IN_PROGRESS", start=-90, deadline=-75, end=-1)
    running = add_reservation(db_session, "IN_PROGRESS", start=0, deadline=15, end=60)
    close_overdue_reservations(db_session, datetime.now(UTC))
    saved = row(db_session, ended)
    assert saved["status"] == "COMPLETED"
    assert saved["check_out_at"] == saved["end_at"]
    assert row(db_session, running)["status"] == "IN_PROGRESS"
