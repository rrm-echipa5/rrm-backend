from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.modules.notifications.models import Notification

# Datele de test (db/seed.sql).
SYSTEM_ADMIN_ELENA = 1
COORDINATOR_ANDREI = 2  # certificat pe SEM, nivel 3, fără expirare
STUDENT_ANA = 3  # certificată pe SEM (nivel 2) și Raman (nivel 1) până la 2027-10-31
ADMIN_MIHAI = 4  # utilizatorul implicit; administrează SEM, TEM și Raman
STUDENT_IOANA = 5  # certificată pe SEM (nivel 1); certificarea pe TEM e revocată
RESEARCHER_RADU = 6  # fără certificări
SEM_ID = 7
TEM_ID = 9
HPC_ID = 10  # administrată de Vlad
RAMAN_ID = 12
UNKNOWN_ID = 999_999

SEM_URL = f"/api/resources/{SEM_ID}/certifications"
TEM_URL = f"/api/resources/{TEM_ID}/certifications"
NEXT_YEAR = (date.today() + timedelta(days=365)).isoformat()


def grant(client: TestClient, url: str = TEM_URL, **overrides: Any) -> Any:
    body = {"userId": RESEARCHER_RADU, "level": 2, "expiresAt": NEXT_YEAR} | overrides
    return client.post(url, json=body)


def certification_id(db_session: Session, user_id: int, resource_id: int) -> int:
    query = text(
        "SELECT id FROM certifications WHERE user_id = :user AND resource_id = :resource"
        " ORDER BY revoked_at IS NULL, id DESC LIMIT 1"
    )
    return int(db_session.scalar(query, {"user": user_id, "resource": resource_id}) or 0)


def expire(db_session: Session, user_id: int, resource_id: int) -> None:
    db_session.execute(
        text(
            "UPDATE certifications SET expires_at = '2026-01-01'"
            " WHERE user_id = :user AND resource_id = :resource"
        ),
        {"user": user_id, "resource": resource_id},
    )


def notifications_for(db_session: Session, user_id: int, notification_type: str) -> list[str]:
    rows = db_session.scalars(
        select(Notification).where(
            Notification.recipient_id == user_id, Notification.type == notification_type
        )
    ).all()
    return sorted(row.channel for row in rows)


# --- Lista ---------------------------------------------------------------------------------


def test_list_resource_certifications_is_paginated_and_sorted_by_name(
    client: TestClient,
) -> None:
    response = client.get(SEM_URL)

    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["user"]["name"] for item in body["content"]] == [
        "Ana Popescu",
        "Andrei Rusu",
        "Ioana Dumitru",
    ]
    assert body["page"] == {"page": 0, "size": 20, "totalElements": 3, "totalPages": 1}
    assert {item["status"] for item in body["content"]} == {"ACTIVE"}


def test_list_filters_by_status_and_text(client: TestClient) -> None:
    revoked = client.get(TEM_URL, params={"status": "REVOKED"}).json()["content"]
    by_email = client.get(SEM_URL, params={"q": "ioana.dumitru"}).json()["content"]

    assert [(item["user"]["name"], item["revokeReason"] is not None) for item in revoked] == [
        ("Ioana Dumitru", True)
    ]
    assert [item["user"]["id"] for item in by_email] == [STUDENT_IOANA]


def test_list_sorts_by_level_descending(client: TestClient) -> None:
    body = client.get(SEM_URL, params={"sort": "level,desc"}).json()

    assert [item["level"] for item in body["content"]] == [3, 2, 1]


def test_list_with_invalid_sort_returns_400(client: TestClient) -> None:
    assert client.get(SEM_URL, params={"sort": "password,asc"}).status_code == 400


# --- Acordarea -----------------------------------------------------------------------------


def test_grant_returns_201_with_location_and_notifies_the_user(
    client: TestClient, db_session: Session
) -> None:
    response = grant(client)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["user"]["id"] == RESEARCHER_RADU
    assert body["resource"] == {"id": TEM_ID, "name": "Microscop electronic TEM"}
    assert body["level"] == 2
    assert body["status"] == "ACTIVE"
    assert body["expiresAt"] == NEXT_YEAR
    assert body["grantedBy"]["id"] == ADMIN_MIHAI
    assert response.headers["Location"].endswith(f"{TEM_URL}/{body['id']}")
    assert notifications_for(db_session, RESEARCHER_RADU, "CERTIFICATION_GRANTED") == [
        "EMAIL",
        "IN_APP",
    ]


def test_grant_without_expiry_never_expires(client: TestClient) -> None:
    response = grant(client, expiresAt=None)

    assert response.status_code == 201, response.text
    assert response.json()["expiresAt"] is None


def test_grant_twice_returns_409_certification_exists(client: TestClient) -> None:
    response = grant(client, url=SEM_URL, userId=STUDENT_ANA)

    assert response.status_code == 409
    assert response.json()["code"] == "CERTIFICATION_EXISTS"


def test_grant_while_an_expired_certification_exists_returns_409(
    client: TestClient, db_session: Session
) -> None:
    expire(db_session, STUDENT_ANA, RAMAN_ID)

    response = grant(client, url=f"/api/resources/{RAMAN_ID}/certifications", userId=STUDENT_ANA)

    # Certificarea expirată se prelungește prin PUT, nu se dublează.
    assert response.status_code == 409
    assert response.json()["code"] == "CERTIFICATION_EXISTS"


def test_grant_to_unknown_user_returns_422(client: TestClient) -> None:
    response = grant(client, userId=UNKNOWN_ID)

    assert response.status_code == 422
    assert response.json()["code"] == "USER_NOT_FOUND"


def test_grant_to_inactive_user_returns_422(client: TestClient, db_session: Session) -> None:
    db_session.execute(text("UPDATE users SET is_active = false WHERE id = 6"))

    response = grant(client)

    assert response.status_code == 422
    assert response.json()["code"] == "USER_NOT_FOUND"


def test_grant_with_expiry_in_the_past_returns_422(client: TestClient) -> None:
    yesterday = (date.today() - timedelta(days=2)).isoformat()

    response = grant(client, expiresAt=yesterday)

    assert response.status_code == 422
    assert response.json()["code"] == "INTERVAL_IN_PAST"


@pytest.mark.parametrize(
    ("field", "value"),
    [("level", 0), ("level", 6), ("userId", 0), ("expiresAt", "31.10.2027")],
)
def test_grant_with_invalid_body_returns_400(client: TestClient, field: str, value: Any) -> None:
    response = grant(client, **{field: value})

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == field


# --- Modificarea ---------------------------------------------------------------------------


def test_update_changes_level_and_expiry(client: TestClient, db_session: Session) -> None:
    cert_id = certification_id(db_session, STUDENT_ANA, SEM_ID)

    response = client.put(f"{SEM_URL}/{cert_id}", json={"level": 4, "expiresAt": NEXT_YEAR})

    assert response.status_code == 200, response.text
    assert response.json()["level"] == 4
    assert response.json()["expiresAt"] == NEXT_YEAR


def test_expired_certification_can_be_extended(client: TestClient, db_session: Session) -> None:
    expire(db_session, STUDENT_ANA, SEM_ID)
    cert_id = certification_id(db_session, STUDENT_ANA, SEM_ID)
    assert client.get(SEM_URL, params={"status": "EXPIRED"}).json()["page"]["totalElements"] == 1

    response = client.put(f"{SEM_URL}/{cert_id}", json={"level": 2, "expiresAt": NEXT_YEAR})

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ACTIVE"


def test_update_of_revoked_certification_returns_409(
    client: TestClient, db_session: Session
) -> None:
    cert_id = certification_id(db_session, STUDENT_IOANA, TEM_ID)

    response = client.put(f"{TEM_URL}/{cert_id}", json={"level": 3})

    assert response.status_code == 409
    assert response.json()["code"] == "INVALID_STATE"


def test_update_with_expiry_in_the_past_returns_422(
    client: TestClient, db_session: Session
) -> None:
    cert_id = certification_id(db_session, STUDENT_ANA, SEM_ID)

    response = client.put(f"{SEM_URL}/{cert_id}", json={"level": 2, "expiresAt": "2020-01-01"})

    assert response.status_code == 422
    assert response.json()["code"] == "INTERVAL_IN_PAST"


def test_certification_of_another_resource_returns_404(
    client: TestClient, db_session: Session
) -> None:
    cert_id = certification_id(db_session, STUDENT_ANA, SEM_ID)

    response = client.put(f"{TEM_URL}/{cert_id}", json={"level": 2})

    assert response.status_code == 404


# --- Retragerea ----------------------------------------------------------------------------


def test_revoke_sets_reason_and_notifies_the_user(client: TestClient, db_session: Session) -> None:
    cert_id = certification_id(db_session, STUDENT_ANA, SEM_ID)

    response = client.post(
        f"{SEM_URL}/{cert_id}/revoke", json={"reason": "  Nu a respectat procedura.  "}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "REVOKED"
    assert body["revokeReason"] == "Nu a respectat procedura."
    assert body["revokedAt"] is not None
    assert notifications_for(db_session, STUDENT_ANA, "CERTIFICATION_REVOKED") == [
        "EMAIL",
        "IN_APP",
    ]


def test_revoke_twice_returns_409(client: TestClient, db_session: Session) -> None:
    cert_id = certification_id(db_session, STUDENT_IOANA, TEM_ID)

    response = client.post(f"{TEM_URL}/{cert_id}/revoke", json={"reason": "Din nou."})

    assert response.status_code == 409


@pytest.mark.parametrize("reason", ["", "ab", "x" * 501])
def test_revoke_with_invalid_reason_returns_400(
    client: TestClient, db_session: Session, reason: str
) -> None:
    cert_id = certification_id(db_session, STUDENT_ANA, SEM_ID)

    response = client.post(f"{SEM_URL}/{cert_id}/revoke", json={"reason": reason})

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "reason"


def test_user_can_be_recertified_after_revocation(client: TestClient, db_session: Session) -> None:
    response = grant(client, userId=STUDENT_IOANA, level=1)

    assert response.status_code == 201, response.text
    statuses = client.get(TEM_URL, params={"q": "Ioana"}).json()["content"]
    assert sorted(item["status"] for item in statuses) == ["ACTIVE", "REVOKED"]


def test_after_revocation_new_requests_need_the_certification_again(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    cert_id = certification_id(db_session, STUDENT_ANA, RAMAN_ID)
    client.post(
        f"/api/resources/{RAMAN_ID}/certifications/{cert_id}/revoke",
        json={"reason": "Procedura nerespectată."},
    )
    as_user(STUDENT_ANA)

    response = client.post(
        "/api/reservations",
        json={
            "resourceId": RAMAN_ID,
            "projectId": 2,
            "start": "2027-04-14T14:00:00+03:00",
            "end": "2027-04-14T15:00:00+03:00",
            "purpose": "Spectre Raman pentru filmele de ZnO.",
        },
    )

    assert response.status_code == 422
    assert response.json()["code"] == "CERTIFICATION_MISSING"
    mine = client.get("/api/users/me/certifications").json()
    assert {item["resource"]["id"]: item["status"] for item in mine}[RAMAN_ID] == "REVOKED"


# --- Drepturile ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("get", f"/api/resources/{HPC_ID}/certifications", None),
        ("post", f"/api/resources/{HPC_ID}/certifications", {"userId": 6, "level": 1}),
    ],
)
def test_administrator_of_another_resource_gets_403(
    client: TestClient, method: str, path: str, body: dict[str, int] | None
) -> None:
    response = client.request(method, path, json=body)

    assert response.status_code == 403
    assert response.json()["code"] == "ACCESS_DENIED"


def test_student_cannot_manage_certifications(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    cert_id = certification_id(db_session, STUDENT_IOANA, SEM_ID)
    as_user(STUDENT_ANA)

    assert client.get(SEM_URL).status_code == 403
    assert grant(client, url=SEM_URL, userId=RESEARCHER_RADU).status_code == 403
    assert client.post(f"{SEM_URL}/{cert_id}/revoke", json={"reason": "Test."}).status_code == 403


def test_system_admin_manages_any_resource(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(SYSTEM_ADMIN_ELENA)

    response = grant(client, url=f"/api/resources/{HPC_ID}/certifications", expiresAt=None)

    assert response.status_code == 201, response.text
    assert response.json()["grantedBy"]["id"] == SYSTEM_ADMIN_ELENA


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", f"/api/resources/{UNKNOWN_ID}/certifications"),
        ("put", f"{SEM_URL}/{UNKNOWN_ID}"),
        ("post", f"{SEM_URL}/{UNKNOWN_ID}/revoke"),
    ],
)
def test_unknown_resource_or_certification_returns_404(
    client: TestClient, method: str, path: str
) -> None:
    body = {"level": 1, "reason": "Motiv de test."}

    assert client.request(method, path, json=body).status_code == 404


def test_certifications_require_authentication(real_auth: TestClient) -> None:
    assert real_auth.get(SEM_URL).status_code == 401
