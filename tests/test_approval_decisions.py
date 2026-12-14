import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.db.session import get_engine
from app.modules.approvals.repository import ApprovalRepository
from app.modules.approvals.service import ApprovalService
from app.modules.notifications.service import NotificationService
from tests.test_approval_requests import (
    ADMIN_MIHAI,
    COORDINATOR_ANDREI,
    COORDINATOR_RADU,
    PENDING_1048,
    PENDING_ADMIN_1042,
    SEM_ID,
    STUDENT_ANA,
    UNKNOWN_ID,
    add_pending,
)

CONCURRENCY_MARKER = "Test KAN-104: decizii simultane"

NOTIFICATIONS = text(
    """
    SELECT recipient_id, type, channel, body FROM notifications
    WHERE reservation_id = :reservation_id AND type = :type
      AND created_at >= now()
    ORDER BY channel
    """
)


# Cererile 1042 și 1048 din seed au intervalul în noiembrie 2026; o cerere începută nu se mai
# poate aproba (KAN-243), așa că testele le mută la aceeași oră, peste 30 de zile.
MOVE_TO_FUTURE = text(
    """
    UPDATE reservations
    SET start_at = start_at + shift, end_at = end_at + shift,
        check_in_deadline = check_in_deadline + shift
    FROM (SELECT date_trunc('day', now()) + interval '30 days' - date_trunc('day', start_at)
          AS shift, id AS shifted_id FROM reservations WHERE id IN (1042, 1048)) AS moved
    WHERE id = moved.shifted_id
    """
)


@pytest.fixture(autouse=True)
def seed_requests_in_the_future(db_session: Session) -> None:
    db_session.execute(MOVE_TO_FUTURE)


def url(reservation_id: int, action: str) -> str:
    return f"/api/reservations/{reservation_id}/{action}"


def notifications(db_session: Session, notification_type: str, reservation_id: int) -> list[Any]:
    return list(
        db_session.execute(
            NOTIFICATIONS, {"reservation_id": reservation_id, "type": notification_type}
        )
    )


def status_of(db_session: Session, reservation_id: int) -> str:
    return str(
        db_session.scalar(
            text("SELECT status FROM reservations WHERE id = :id"), {"id": reservation_id}
        )
    )


def test_coordinator_approval_confirms_a_coordinator_flow_request(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_pending(db_session, day=30)
    as_user(COORDINATOR_ANDREI)

    response = client.post(url(reservation_id, "approve"), json={"comment": "  Spor la lucru.  "})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "CONFIRMED"
    [approval] = body["approvals"]
    assert approval["stage"] == "COORDINATOR"
    assert approval["decision"] == "APPROVED"
    assert approval["approver"]["id"] == COORDINATOR_ANDREI
    assert approval["comment"] == "Spor la lucru."
    sent = notifications(db_session, "RESERVATION_CONFIRMED", reservation_id)
    assert [(row.recipient_id, row.channel) for row in sent] == [
        (STUDENT_ANA, "EMAIL"),
        (STUDENT_ANA, "IN_APP"),
    ]
    assert "Comentariu: Spor la lucru." in sent[0].body


def test_approval_body_is_optional(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_pending(db_session, day=31)
    as_user(COORDINATOR_ANDREI)

    response = client.post(url(reservation_id, "approve"))

    assert response.status_code == 200
    assert response.json()["approvals"][0]["comment"] is None


def test_1048_is_blocked_by_the_missing_certification(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(COORDINATOR_ANDREI)

    response = client.post(url(PENDING_1048, "approve"))

    assert response.status_code == 422
    assert response.json()["code"] == "CERTIFICATION_MISSING"


def test_two_stage_flow_goes_through_the_resource_admin(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_pending(
        db_session, day=40, resource_id=SEM_ID, approval_flow="COORDINATOR_AND_ADMIN"
    )
    as_user(COORDINATOR_ANDREI)

    first = client.post(url(reservation_id, "approve"))

    assert first.status_code == 200
    assert first.json()["status"] == "PENDING_ADMIN"
    assert [
        row.recipient_id for row in notifications(db_session, "APPROVAL_REQUIRED", reservation_id)
    ] == [ADMIN_MIHAI, ADMIN_MIHAI]
    assert notifications(db_session, "RESERVATION_CONFIRMED", reservation_id) == []

    as_user(ADMIN_MIHAI)
    second = client.post(url(reservation_id, "approve"))

    assert second.status_code == 200
    body = second.json()
    assert body["status"] == "CONFIRMED"
    assert [(item["stage"], item["decision"]) for item in body["approvals"]] == [
        ("COORDINATOR", "APPROVED"),
        ("RESOURCE_ADMIN", "APPROVED"),
    ]
    assert {
        row.recipient_id
        for row in notifications(db_session, "RESERVATION_CONFIRMED", reservation_id)
    } == {STUDENT_ANA}


def test_resource_admin_confirms_1042(client: TestClient, db_session: Session) -> None:
    used_before = db_session.scalar(text("SELECT used_hours FROM project_budgets WHERE id = 1"))

    response = client.post(url(PENDING_ADMIN_1042, "approve"))

    assert response.status_code == 200
    assert response.json()["status"] == "CONFIRMED"
    used_after = db_session.scalar(text("SELECT used_hours FROM project_budgets WHERE id = 1"))
    assert used_after == used_before + 2


def test_rejection_frees_the_slot_and_notifies_the_student_with_the_reason(
    client: TestClient, db_session: Session
) -> None:
    response = client.post(
        url(PENDING_ADMIN_1042, "reject"),
        json={"reason": "Microscopul este rezervat pentru curs."},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "REJECTED"
    assert body["approvals"][-1]["stage"] == "RESOURCE_ADMIN"
    assert body["approvals"][-1]["decision"] == "REJECTED"
    assert body["approvals"][-1]["comment"] == "Microscopul este rezervat pentru curs."
    sent = notifications(db_session, "RESERVATION_REJECTED", PENDING_ADMIN_1042)
    assert {row.recipient_id for row in sent} == {STUDENT_ANA}
    assert "Motiv: Microscopul este rezervat pentru curs." in sent[0].body
    slot = db_session.execute(
        text("SELECT resource_id, start_at, end_at FROM reservations WHERE id = :id"),
        {"id": PENDING_ADMIN_1042},
    ).one()
    db_session.execute(
        text(
            "INSERT INTO reservations (resource_id, requester_id, project_id, start_at, end_at,"
            " purpose, status, approval_flow, check_in_deadline)"
            " VALUES (:resource_id, 5, 1, :start_at, :end_at, 'Interval eliberat', 'PENDING',"
            " 'COORDINATOR', CAST(:start_at AS timestamptz) + interval '15 minutes')"
        ),
        dict(slot._mapping),
    )


@pytest.mark.parametrize("reason", [None, "", "  ", "ab", "x" * 501])
def test_rejection_needs_a_reason(client: TestClient, reason: str | None) -> None:
    payload = {} if reason is None else {"reason": reason}

    response = client.post(url(PENDING_ADMIN_1042, "reject"), json=payload)

    assert response.status_code == 400


def test_rejection_is_allowed_when_the_approval_is_blocked(
    client: TestClient, db_session: Session
) -> None:
    db_session.execute(text("UPDATE resources SET status = 'MAINTENANCE' WHERE id = 7"))

    response = client.post(
        url(PENDING_ADMIN_1042, "reject"), json={"reason": "Resursă în service."}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "REJECTED"


@pytest.mark.parametrize(
    ("statement", "code"),
    [
        ("UPDATE resources SET status = 'MAINTENANCE' WHERE id = 7", "RESOURCE_NOT_ACTIVE"),
        (
            "UPDATE certifications SET revoked_at = now(), revoked_by = 4,"
            " revoke_reason = 'Test' WHERE user_id = 3 AND resource_id = 7",
            "CERTIFICATION_MISSING",
        ),
        ("DELETE FROM team_members WHERE team_id = 1 AND user_id = 3", "NOT_PROJECT_MEMBER"),
        ("UPDATE projects SET budget_hours = 5 WHERE id = 1", "BUDGET_EXCEEDED"),
    ],
)
def test_each_failed_check_blocks_the_approval(
    client: TestClient, db_session: Session, statement: str, code: str
) -> None:
    db_session.execute(text(statement))
    db_session.commit()

    response = client.post(url(PENDING_ADMIN_1042, "approve"))

    assert response.status_code == 422
    assert response.json()["code"] == code
    assert status_of(db_session, PENDING_ADMIN_1042) == "PENDING_ADMIN"
    assert (
        db_session.scalar(
            text(
                "SELECT count(*) FROM approvals"
                " WHERE reservation_id = :id AND stage = 'RESOURCE_ADMIN'"
            ),
            {"id": PENDING_ADMIN_1042},
        )
        == 0
    )


def test_exceeded_budget_notifies_the_coordinator(client: TestClient, db_session: Session) -> None:
    db_session.execute(text("UPDATE projects SET budget_hours = 5 WHERE id = 1"))
    db_session.commit()

    response = client.post(url(PENDING_ADMIN_1042, "approve"))

    assert response.status_code == 422
    sent = notifications(db_session, "BUDGET_EXCEEDED", PENDING_ADMIN_1042)
    assert [(row.recipient_id, row.channel) for row in sent] == [
        (COORDINATOR_ANDREI, "EMAIL"),
        (COORDINATOR_ANDREI, "IN_APP"),
    ]


def test_coordinator_who_approves_is_not_notified_about_the_budget(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_pending(db_session, day=32)
    db_session.execute(text("UPDATE projects SET budget_hours = 1 WHERE id = 1"))
    db_session.commit()
    as_user(COORDINATOR_ANDREI)

    response = client.post(url(reservation_id, "approve"))

    assert response.status_code == 422
    assert response.json()["code"] == "BUDGET_EXCEEDED"
    assert notifications(db_session, "BUDGET_EXCEEDED", reservation_id) == []


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_only_the_stage_approver_decides(
    client: TestClient, as_user: Callable[[int], None], action: str
) -> None:
    payload = {"reason": "Nu se poate."}
    for user_id in (COORDINATOR_ANDREI, COORDINATOR_RADU, STUDENT_ANA):
        as_user(user_id)
        assert client.post(url(PENDING_ADMIN_1042, action), json=payload).status_code == 403


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_a_decided_request_is_a_conflict(client: TestClient, action: str) -> None:
    assert client.post(url(PENDING_ADMIN_1042, "approve")).status_code == 200

    response = client.post(url(PENDING_ADMIN_1042, action), json={"reason": "Prea târziu."})

    assert response.status_code == 409
    assert response.json()["code"] == "INVALID_STATE"


def test_unknown_request_is_not_found(client: TestClient) -> None:
    assert client.post(url(UNKNOWN_ID, "approve")).status_code == 404
    assert client.post(url(UNKNOWN_ID, "reject"), json={"reason": "Nu există."}).status_code == 404


# --- Decizii simultane, pe conexiuni separate (datele se salvează și se șterg la final) ----


def delete_marked() -> None:
    with get_engine().begin() as connection:
        connection.execute(
            text(
                "DELETE FROM notifications WHERE reservation_id IN"
                " (SELECT id FROM reservations WHERE purpose = :purpose)"
            ),
            {"purpose": CONCURRENCY_MARKER},
        )
        connection.execute(
            text("DELETE FROM reservations WHERE purpose = :purpose"),
            {"purpose": CONCURRENCY_MARKER},
        )


@pytest.fixture
def committed_request() -> Iterator[int]:
    delete_marked()
    with get_engine().begin() as connection:
        reservation_id = connection.scalar(
            text(
                """
                INSERT INTO reservations (resource_id, requester_id, project_id, start_at, end_at,
                                          purpose, status, approval_flow, check_in_deadline)
                VALUES (12, 3, 1, '2027-06-02 10:00+03', '2027-06-02 11:00+03', :purpose,
                        'PENDING', 'COORDINATOR', '2027-06-02 10:15+03')
                RETURNING id
                """
            ),
            {"purpose": CONCURRENCY_MARKER},
        )
    assert reservation_id is not None
    yield int(reservation_id)
    delete_marked()


def decide_in_own_session(
    reservation_id: int, action: str, results: list[Any], barrier: threading.Barrier
) -> None:
    with Session(get_engine(), expire_on_commit=False) as session:
        service = ApprovalService(
            ApprovalRepository(session), COORDINATOR_ANDREI, NotificationService(session)
        )
        barrier.wait(timeout=10)
        try:
            if action == "approve":
                results.append(service.approve(reservation_id, None))
            else:
                results.append(service.reject(reservation_id, "Decizie simultană."))
        except ApiError as error:
            session.rollback()
            results.append(error)


def test_two_simultaneous_decisions_one_wins(committed_request: int) -> None:
    results: list[Any] = []
    barrier = threading.Barrier(2)
    threads = [
        threading.Thread(
            target=decide_in_own_session, args=(committed_request, action, results, barrier)
        )
        for action in ("approve", "reject")
    ]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    errors = [result for result in results if isinstance(result, ApiError)]
    decided = [result for result in results if not isinstance(result, ApiError)]
    assert len(decided) == 1
    assert len(errors) == 1
    assert errors[0].code == "INVALID_STATE"
    with get_engine().connect() as connection:
        approvals = connection.scalar(
            text("SELECT count(*) FROM approvals WHERE reservation_id = :id"),
            {"id": committed_request},
        )
    assert approvals == 1


def test_approval_waits_for_the_project_lock_and_sees_the_new_budget(
    committed_request: int,
) -> None:
    results: list[Any] = []
    with get_engine().connect() as connection:
        budget = connection.scalar(text("SELECT budget_hours FROM projects WHERE id = 1"))
    try:
        with Session(get_engine()) as holder:
            holder.execute(text("SELECT id FROM projects WHERE id = 1 FOR UPDATE"))
            thread = threading.Thread(
                target=decide_in_own_session,
                args=(committed_request, "approve", results, threading.Barrier(1)),
            )
            thread.start()
            time.sleep(0.5)
            assert thread.is_alive()
            holder.execute(text("UPDATE projects SET budget_hours = 0 WHERE id = 1"))
            holder.commit()
        thread.join(timeout=20)
    finally:
        with get_engine().begin() as connection:
            connection.execute(
                text("UPDATE projects SET budget_hours = :budget WHERE id = 1"), {"budget": budget}
            )

    assert len(results) == 1
    assert isinstance(results[0], ApiError)
    assert results[0].code == "BUDGET_EXCEEDED"
