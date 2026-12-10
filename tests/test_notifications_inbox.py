from collections.abc import Callable

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

COORDINATOR_ANDREI = 2  # 2 notificări in-app necitite în datele de test
STUDENT_ANA = 3  # o notificare in-app și una pe e-mail
ADMIN_MIHAI = 4  # o notificare in-app
UNKNOWN_ID = 999_999

URL = "/api/users/me/notifications"

INSERT_NOTIFICATION = text(
    """
    INSERT INTO notifications (recipient_id, channel, type, title, body, created_at)
    VALUES (:recipient_id, 'IN_APP', 'RESERVATION_REMINDER', :title, 'Test',
            '2026-11-10 10:00+02'::timestamptz + make_interval(mins => :minute))
    RETURNING id
    """
)


def notification_id(db_session: Session, recipient_id: int, channel: str = "IN_APP") -> int:
    query = text(
        "SELECT min(id) FROM notifications WHERE recipient_id = :recipient AND channel = :channel"
    )
    found = db_session.scalar(query, {"recipient": recipient_id, "channel": channel})
    assert found is not None
    return int(found)


def add_notification(db_session: Session, recipient_id: int, title: str, minute: int) -> int:
    created = db_session.scalar(
        INSERT_NOTIFICATION, {"recipient_id": recipient_id, "title": title, "minute": minute}
    )
    assert created is not None
    return int(created)


def unread_count(client: TestClient) -> int:
    return int(client.get(URL).json()["unreadCount"])


def test_coordinator_has_two_unread_notifications_newest_first(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(COORDINATOR_ANDREI)

    response = client.get(URL)

    assert response.status_code == 200
    body = response.json()
    assert body["unreadCount"] == 2
    assert body["page"] == {"page": 0, "size": 20, "totalElements": 2, "totalPages": 1}
    assert [item["type"] for item in body["content"]] == [
        "RESERVATION_CANCELLED_MAINTENANCE",
        "APPROVAL_REQUIRED",
    ]
    first = body["content"][0]
    assert first["reservationId"] == 1044
    assert first["maintenanceId"] == 31
    assert first["readAt"] is None


def test_email_rows_are_not_listed(client: TestClient, as_user: Callable[[int], None]) -> None:
    as_user(STUDENT_ANA)

    body = client.get(URL).json()

    assert body["page"]["totalElements"] == 1
    assert body["unreadCount"] == 1
    assert body["content"][0]["type"] == "RESERVATION_CANCELLED_MAINTENANCE"


def test_paging_and_unread_only(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    older = add_notification(db_session, ADMIN_MIHAI, "Mai veche", minute=1)
    newer = add_notification(db_session, ADMIN_MIHAI, "Mai nouă", minute=2)
    db_session.execute(
        text("UPDATE notifications SET read_at = now() WHERE id = :id"), {"id": newer}
    )
    as_user(ADMIN_MIHAI)

    first_page = client.get(URL, params={"size": 2}).json()
    second_page = client.get(URL, params={"size": 2, "page": 1}).json()
    unread = client.get(URL, params={"unreadOnly": True}).json()

    assert [item["id"] for item in first_page["content"]] == [newer, older]
    assert first_page["page"] == {"page": 0, "size": 2, "totalElements": 3, "totalPages": 2}
    assert len(second_page["content"]) == 1
    assert newer not in [item["id"] for item in unread["content"]]
    assert unread["page"]["totalElements"] == 2
    assert unread["unreadCount"] == first_page["unreadCount"] == 2


def test_mark_read_is_idempotent(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    as_user(COORDINATOR_ANDREI)
    target = notification_id(db_session, COORDINATOR_ANDREI)

    first = client.post(f"{URL}/{target}/read")
    second = client.post(f"{URL}/{target}/read")

    assert first.status_code == 200
    assert first.json()["id"] == target
    assert first.json()["readAt"] is not None
    assert second.json()["readAt"] == first.json()["readAt"]
    assert unread_count(client) == 1


def test_other_users_or_email_notifications_are_not_found(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    others = notification_id(db_session, COORDINATOR_ANDREI)
    email = notification_id(db_session, STUDENT_ANA, channel="EMAIL")
    as_user(STUDENT_ANA)

    for target in (others, email, UNKNOWN_ID):
        response = client.post(f"{URL}/{target}/read")
        assert response.status_code == 404
        assert response.json()["code"] == "NOT_FOUND"
    as_user(COORDINATOR_ANDREI)
    assert unread_count(client) == 2


def test_read_all_marks_only_my_notifications(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(COORDINATOR_ANDREI)

    response = client.post(f"{URL}/read-all")

    assert response.status_code == 204
    assert unread_count(client) == 0
    assert client.post(f"{URL}/read-all").status_code == 204
    as_user(ADMIN_MIHAI)
    assert unread_count(client) == 1


def test_notifications_require_a_token(real_auth: TestClient) -> None:
    assert real_auth.get(URL).status_code == 401
    assert real_auth.post(f"{URL}/read-all").status_code == 401
