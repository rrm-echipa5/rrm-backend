from collections.abc import Callable
from typing import Any

import pytest
from aiosmtplib import SMTPException
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.modules.notifications import service as service_module
from app.modules.notifications.models import Notification
from app.modules.notifications.outbox import deliver_emails

COORDINATOR_ANDREI = 2  # coordonează echipa 1 (proiectele 1 și 2)
STUDENT_ANA = 3
SEM_ID = 7  # flux COORDINATOR_AND_ADMIN
HPC_ID = 10  # flux AUTO
RAMAN_ID = 12  # flux COORDINATOR
PROJECT_ZNO = 2  # echipa 1
PROJECT_MD = 3  # echipa 2

DAY = "2027-04-14"
NEW_REQUEST = "Cerere nouă: Spectrometru Raman"
BUDGET = "Buget depășit: Filme subțiri de ZnO"


def at(time: str) -> str:
    return f"{DAY}T{time}:00+03:00"


def create(client: TestClient, **overrides: Any) -> Any:
    request = {
        "resourceId": RAMAN_ID,
        "projectId": PROJECT_ZNO,
        "start": at("14:00"),
        "end": at("15:30"),
        "purpose": "Spectre Raman pentru filmele de ZnO.",
    }
    return client.post("/api/reservations", json=request | overrides)


def notifications(db_session: Session, title: str) -> list[Notification]:
    statement = (
        select(Notification)
        .where(Notification.title == title, Notification.body.contains("14.04.2027"))
        .order_by(Notification.channel)
    )
    return list(db_session.scalars(statement))


def leave_one_budget_hour(db_session: Session) -> None:
    db_session.execute(
        text(
            """
            UPDATE projects
            SET budget_hours = budget_hours
                - (SELECT remaining_hours FROM project_budgets WHERE id = :id) + 1
            WHERE id = :id
            """
        ),
        {"id": PROJECT_ZNO},
    )
    db_session.commit()


@pytest.fixture
def delivered(monkeypatch: pytest.MonkeyPatch) -> list[list[int]]:
    sent: list[list[int]] = []
    monkeypatch.setattr(service_module, "deliver_after_commit", sent.append)
    return sent


class FailingSmtp:
    def send(self, to: str, subject: str, body: str) -> None:
        raise SMTPException("421 Service not available")


def test_pending_request_notifies_the_coordinator_in_app_and_by_email(
    client: TestClient,
    db_session: Session,
    as_user: Callable[[int], None],
    delivered: list[list[int]],
) -> None:
    as_user(STUDENT_ANA)

    response = create(client)

    assert response.status_code == 201, response.text
    reservation_id = response.json()["id"]
    email, in_app = notifications(db_session, NEW_REQUEST)
    for notification in (email, in_app):
        assert notification.recipient_id == COORDINATOR_ANDREI
        assert notification.type == "APPROVAL_REQUIRED"
        assert notification.reservation_id == reservation_id
        assert notification.body == (
            "Ana Popescu a cerut Spectrometru Raman pe 14.04.2027, 14:00-15:30, "
            "pentru proiectul Filme subțiri de ZnO."
        )
    assert (email.channel, in_app.channel) == ("EMAIL", "IN_APP")
    assert delivered == [[email.id]]


def test_two_stage_flow_also_notifies_the_coordinator_first(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)

    response = create(client, resourceId=SEM_ID)

    assert response.status_code == 201, response.text
    recipients = db_session.scalars(
        select(Notification.recipient_id).where(
            Notification.reservation_id == response.json()["id"]
        )
    ).all()
    assert recipients == [COORDINATOR_ANDREI, COORDINATOR_ANDREI]


@pytest.mark.parametrize(
    ("user_id", "overrides"),
    [
        (STUDENT_ANA, {"resourceId": HPC_ID, "start": at("09:00"), "end": at("12:00")}),
        (COORDINATOR_ANDREI, {"resourceId": SEM_ID}),
    ],
)
def test_confirmed_request_sends_no_notification(
    client: TestClient,
    db_session: Session,
    as_user: Callable[[int], None],
    delivered: list[list[int]],
    user_id: int,
    overrides: dict[str, Any],
) -> None:
    as_user(user_id)

    response = create(client, **overrides)

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "CONFIRMED"
    count = db_session.scalar(
        select(Notification.id).where(Notification.reservation_id == response.json()["id"])
    )
    assert count is None
    assert delivered == []


def test_budget_exceeded_notifies_the_coordinator_without_saving_the_request(
    client: TestClient,
    db_session: Session,
    as_user: Callable[[int], None],
    delivered: list[list[int]],
) -> None:
    leave_one_budget_hour(db_session)
    as_user(STUDENT_ANA)

    response = create(client)

    assert response.status_code == 422
    assert response.json()["code"] == "BUDGET_EXCEEDED"
    email, in_app = notifications(db_session, BUDGET)
    for notification in (email, in_app):
        assert notification.recipient_id == COORDINATOR_ANDREI
        assert notification.type == "BUDGET_EXCEEDED"
        assert notification.reservation_id is None
        assert notification.body == (
            "Ana Popescu a cerut Spectrometru Raman pe 14.04.2027, 14:00-15:30, dar bugetul "
            "proiectului Filme subțiri de ZnO nu mai acoperă cererea."
        )
    assert delivered == []
    assert email.sent_at is None
    assert notifications(db_session, NEW_REQUEST) == []
    saved = db_session.scalar(
        text("SELECT count(*) FROM reservations WHERE start_at = :start"), {"start": at("14:00")}
    )
    assert saved == 0


def test_coordinator_over_budget_gets_only_the_error(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    leave_one_budget_hour(db_session)
    as_user(COORDINATOR_ANDREI)

    response = create(client, resourceId=SEM_ID)

    assert response.json()["code"] == "BUDGET_EXCEEDED"
    assert notifications(db_session, "Buget depășit: Filme subțiri de ZnO") == []


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"projectId": PROJECT_MD}, "NOT_PROJECT_MEMBER"),
        ({"end": at("17:00")}, "DURATION_OUT_OF_RANGE"),
    ],
)
def test_other_rejections_send_no_notification(
    client: TestClient,
    db_session: Session,
    as_user: Callable[[int], None],
    delivered: list[list[int]],
    overrides: dict[str, Any],
    code: str,
) -> None:
    as_user(STUDENT_ANA)

    response = create(client, **overrides)

    assert response.status_code == 422
    assert response.json()["code"] == code
    assert notifications(db_session, NEW_REQUEST) == []
    assert delivered == []


def test_conflicting_request_sends_no_notification(
    client: TestClient,
    db_session: Session,
    as_user: Callable[[int], None],
    delivered: list[list[int]],
) -> None:
    as_user(STUDENT_ANA)
    assert create(client).status_code == 201
    delivered.clear()

    response = create(client)

    assert response.status_code == 409
    assert len(notifications(db_session, NEW_REQUEST)) == 2
    assert delivered == []


def test_failed_email_keeps_the_request(
    client: TestClient,
    db_session: Session,
    as_user: Callable[[int], None],
    delivered: list[list[int]],
) -> None:
    as_user(STUDENT_ANA)
    reservation_id = create(client).json()["id"]
    email, _ = notifications(db_session, NEW_REQUEST)

    deliver_emails(db_session, FailingSmtp(), notification_ids=[email.id])

    status = db_session.scalar(
        text("SELECT status FROM reservations WHERE id = :id"), {"id": reservation_id}
    )
    assert status == "PENDING"
    assert email.sent_at is None
    assert email.send_attempts == 1
