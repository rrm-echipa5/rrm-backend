"""O rezervare nu se mai anulează după ce i-a început intervalul (KAN-249)."""

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.test_reservation_check_in import COORDINATOR_ANDREI, STUDENT_ANA, add_reservation, row

ENDED_1043 = 1043  # Ioana, Cluster HPC, 10.11.2026: confirmată, intervalul s-a terminat
STUDENT_IOANA = 5


@pytest.mark.parametrize(
    ("status", "start", "end"), [("CONFIRMED", -5, 60), ("PENDING", -5, 60), ("CONFIRMED", 0, 60)]
)
def test_a_started_reservation_cannot_be_cancelled(
    client: TestClient,
    db_session: Session,
    as_user: Callable[[int], None],
    status: str,
    start: int,
    end: int,
) -> None:
    reservation_id = add_reservation(db_session, status, start=start, end=end)
    as_user(STUDENT_ANA)

    response = client.post(f"/api/reservations/{reservation_id}/cancel")

    assert response.status_code == 422
    assert response.json()["code"] == "INTERVAL_IN_PAST"
    assert row(db_session, reservation_id)["status"] == status


def test_an_ended_reservation_cannot_be_cancelled(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_IOANA)

    response = client.post(f"/api/reservations/{ENDED_1043}/cancel")

    assert response.status_code == 422
    assert row(db_session, ENDED_1043)["status"] == "CONFIRMED"


def test_the_coordinator_cannot_cancel_it_either(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_reservation(db_session, "CONFIRMED", start=-5)
    as_user(COORDINATOR_ANDREI)

    response = client.post(f"/api/reservations/{reservation_id}/cancel")

    assert response.status_code == 422


def test_a_reservation_starting_soon_can_still_be_cancelled(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_reservation(db_session, "CONFIRMED", start=2, deadline=17, end=60)
    as_user(STUDENT_ANA)

    response = client.post(f"/api/reservations/{reservation_id}/cancel")

    assert response.status_code == 200
    assert row(db_session, reservation_id)["status"] == "CANCELLED"
