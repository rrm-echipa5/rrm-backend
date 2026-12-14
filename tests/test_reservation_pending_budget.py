"""Bugetul liber la crearea unei cereri ține cont și de cererile în așteptare (KAN-242)."""

from collections.abc import Callable

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_reservation_create import (
    PROJECT_ZNO,
    STUDENT_ANA,
    add_reservation,
    assert_problem,
    at,
    create,
)


def set_remaining_hours(db_session: Session, hours: int) -> None:
    """Lasă proiectului ZnO exact `hours` ore libere în bugetul confirmat."""
    db_session.execute(
        text(
            """
            UPDATE projects
            SET budget_hours = budget_hours
                - (SELECT remaining_hours FROM project_budgets WHERE id = :id) + :hours
            WHERE id = :id
            """
        ),
        {"id": PROJECT_ZNO, "hours": hours},
    )


def test_pending_requests_count_against_the_free_budget(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    set_remaining_hours(db_session, 2)
    add_reservation(db_session, at("09:00"), at("10:00"))
    add_reservation(db_session, at("10:30"), at("11:00"), status="PENDING_ADMIN")
    as_user(STUDENT_ANA)
    assert_problem(
        create(client),
        422,
        "BUDGET_EXCEEDED",
        "Proiectul mai are 2 h din buget, din care 1.5 h sunt cerute deja în cereri care "
        "așteaptă aprobarea, iar cererea are 1 h.",
    )
    assert create(client, end=at("14:30")).status_code == 201


def test_many_small_requests_cannot_exceed_the_budget_together(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    set_remaining_hours(db_session, 3)
    as_user(STUDENT_ANA)
    statuses = [
        create(
            client, start=at(f"{hour:02d}:00", day), end=at(f"{hour + 1:02d}:00", day)
        ).status_code
        for day in ("2027-04-14", "2027-04-15")
        for hour in (9, 11)
    ]
    assert statuses == [201, 201, 201, 422]


def test_finished_and_past_requests_do_not_hold_the_budget(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    set_remaining_hours(db_session, 1)
    add_reservation(db_session, at("09:00"), at("10:00"), status="REJECTED")
    add_reservation(db_session, at("10:30"), at("11:30"), status="CANCELLED")
    add_reservation(db_session, at("09:00", "2026-01-12"), at("10:00", "2026-01-12"))
    as_user(STUDENT_ANA)
    assert create(client).status_code == 201
