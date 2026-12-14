"""Teste pentru token-ul de acces, `POST /auth/refresh` și `POST /auth/logout` (KAN-66)."""

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ForbiddenError
from app.modules.auth.dependencies import require_roles
from app.modules.auth.models import RefreshToken
from app.modules.auth.security import hash_token
from app.modules.users.models import User

PASSWORD = "Test-RRM-2026!"  # noqa: S105 - parola publică a datelor de test
MIHAI = "mihai.ionescu@usv.ro"  # id 4, RESOURCE_ADMIN, fără 2 pași
IOANA = "ioana.dumitru@student.usv.ro"  # id 5, STUDENT, fără 2 pași
MIHAI_ID = 4
IOANA_ID = 5
PROTECTED = "/api/resources"
NEW_RESOURCE = {"name": "Resursă de test KAN-66", "categoryId": 1, "approvalFlow": "AUTO"}
SESSION_EXPIRED = "Sesiunea a expirat. Autentifică-te din nou."


def login(client: TestClient, email: str = MIHAI) -> dict[str, Any]:
    """Login fără 2 pași; întoarce token-urile."""
    response = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200
    tokens: dict[str, Any] = response.json()["tokens"]
    return tokens


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def assert_token_invalid(response: Any) -> None:
    """Răspunsul e 401 `TOKEN_INVALID`, fără date."""
    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["code"] == "TOKEN_INVALID"
    assert body["detail"] == SESSION_EXPIRED


def sign(claims: dict[str, Any], secret: str | None = None) -> str:
    settings = get_settings()
    return jwt.encode(claims, secret or settings.jwt_secret, algorithm=settings.jwt_algorithm)


def valid_claims(client: TestClient, email: str = MIHAI) -> dict[str, Any]:
    """Claim-urile unui token de acces adevărat (implicit al lui Mihai)."""
    settings = get_settings()
    token = login(client, email)["accessToken"]
    claims: dict[str, Any] = jwt.decode(
        token, settings.jwt_secret, algorithms=[settings.jwt_algorithm]
    )
    return claims


# Token-ul de acces pe endpoint-uri -------------------------------------------------------------


def test_protected_endpoint_without_token_is_rejected(real_auth: TestClient) -> None:
    assert_token_invalid(real_auth.get(PROTECTED))
    assert_token_invalid(real_auth.post(PROTECTED, json=NEW_RESOURCE))


def test_protected_endpoint_with_valid_token_is_allowed(real_auth: TestClient) -> None:
    tokens = login(real_auth)

    response = real_auth.get(PROTECTED, headers=bearer(tokens["accessToken"]))

    assert response.status_code == 200


def test_request_is_made_as_the_user_from_the_token(real_auth: TestClient) -> None:
    mihai = login(real_auth, MIHAI)["accessToken"]
    ioana = login(real_auth, IOANA)["accessToken"]

    # Același corp: administratorul de resursă poate adăuga, studentul nu.
    assert real_auth.post(PROTECTED, json=NEW_RESOURCE, headers=bearer(mihai)).status_code == 201
    denied = real_auth.post(PROTECTED, json=NEW_RESOURCE, headers=bearer(ioana))
    assert denied.status_code == 403
    assert denied.json()["code"] == "ACCESS_DENIED"


def test_role_is_read_from_database_not_from_token(
    real_auth: TestClient, db_session: Session
) -> None:
    token = login(real_auth, MIHAI)["accessToken"]
    db_session.execute(update(User).where(User.id == MIHAI_ID).values(role="STUDENT"))

    response = real_auth.post(PROTECTED, json=NEW_RESOURCE, headers=bearer(token))

    assert response.status_code == 403


@pytest.mark.parametrize(
    "header",
    ["Basic bWloYWk6cGFyb2xh", "Bearer", "Bearer nu-e-un-jwt", "Token abc.def.ghi"],
)
def test_malformed_authorization_header_is_rejected(real_auth: TestClient, header: str) -> None:
    assert_token_invalid(real_auth.get(PROTECTED, headers={"Authorization": header}))


def test_expired_token_is_rejected(real_auth: TestClient) -> None:
    claims = valid_claims(real_auth)
    past = datetime.now(UTC) - timedelta(hours=1)
    expired = sign(claims | {"iat": past - timedelta(minutes=15), "exp": past})

    assert_token_invalid(real_auth.get(PROTECTED, headers=bearer(expired)))


def test_token_signed_with_another_key_is_rejected(real_auth: TestClient) -> None:
    forged = sign(valid_claims(real_auth) | {"role": "SYSTEM_ADMIN"}, secret="alta-cheie-" * 4)

    assert_token_invalid(real_auth.get(PROTECTED, headers=bearer(forged)))


def test_token_with_changed_payload_and_original_signature_is_rejected(
    real_auth: TestClient,
) -> None:
    header, payload, signature = login(real_auth)["accessToken"].split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    changed = base64.urlsafe_b64encode(json.dumps(claims | {"sub": "1"}).encode()).rstrip(b"=")

    token = f"{header}.{changed.decode()}.{signature}"

    assert_token_invalid(real_auth.get(PROTECTED, headers=bearer(token)))


def test_unsigned_token_with_alg_none_is_rejected(real_auth: TestClient) -> None:
    unsigned = jwt.encode(
        valid_claims(real_auth) | {"role": "SYSTEM_ADMIN"}, None, algorithm="none"
    )

    assert_token_invalid(real_auth.get(PROTECTED, headers=bearer(unsigned)))


@pytest.mark.parametrize("missing", ["sub", "sid", "exp", "iat"])
def test_token_without_required_claim_is_rejected(real_auth: TestClient, missing: str) -> None:
    claims = valid_claims(real_auth)
    del claims[missing]

    assert_token_invalid(real_auth.get(PROTECTED, headers=bearer(sign(claims))))


def test_token_of_deactivated_user_is_rejected(real_auth: TestClient, db_session: Session) -> None:
    token = login(real_auth)["accessToken"]
    db_session.execute(update(User).where(User.id == MIHAI_ID).values(is_active=False))

    assert_token_invalid(real_auth.get(PROTECTED, headers=bearer(token)))


def test_token_of_another_users_session_is_rejected(real_auth: TestClient) -> None:
    # sid-ul sesiunii Ioanei pus într-un token al lui Mihai, semnat corect.
    ioana_sid = valid_claims(real_auth, IOANA)["sid"]
    token = sign(valid_claims(real_auth) | {"sid": ioana_sid})

    assert_token_invalid(real_auth.get(PROTECTED, headers=bearer(token)))


def test_health_and_login_need_no_token(real_auth: TestClient) -> None:
    assert real_auth.get("/api/health").status_code == 200
    assert (
        real_auth.post("/api/auth/login", json={"email": MIHAI, "password": PASSWORD}).status_code
        == 200
    )


# Verificarea rolului ------------------------------------------------------------------------


def test_require_roles_allows_listed_roles_and_rejects_the_rest() -> None:
    check = require_roles("STUDENT", "RESEARCHER")
    student = User(id=5, role="STUDENT")
    admin = User(id=4, role="RESOURCE_ADMIN")

    assert check(student) is student
    with pytest.raises(ForbiddenError):
        check(admin)


# Reînnoirea token-ului ----------------------------------------------------------------------


def test_refresh_returns_new_tokens_and_invalidates_the_old_ones(
    real_auth: TestClient, db_session: Session
) -> None:
    first = login(real_auth)

    response = real_auth.post("/api/auth/refresh", json={"refreshToken": first["refreshToken"]})

    assert response.status_code == 200
    second = response.json()
    assert second["tokenType"] == "Bearer"
    assert second["expiresIn"] == 900
    assert second["refreshToken"] != first["refreshToken"]
    assert "deviceToken" not in second
    # Token-ul de acces nou funcționează, cel vechi nu (sesiunea lui e închisă).
    assert real_auth.get(PROTECTED, headers=bearer(second["accessToken"])).status_code == 200
    assert_token_invalid(real_auth.get(PROTECTED, headers=bearer(first["accessToken"])))
    old = db_session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(first["refreshToken"]))
    )
    assert old is not None
    assert old.revoked_at is not None


def test_refresh_token_can_be_used_only_once(real_auth: TestClient) -> None:
    tokens = login(real_auth)
    body = {"refreshToken": tokens["refreshToken"]}
    assert real_auth.post("/api/auth/refresh", json=body).status_code == 200

    assert_token_invalid(real_auth.post("/api/auth/refresh", json=body))


def test_reusing_a_rotated_refresh_token_closes_the_new_session(real_auth: TestClient) -> None:
    stolen = login(real_auth)
    renewed = real_auth.post("/api/auth/refresh", json={"refreshToken": stolen["refreshToken"]})
    assert renewed.status_code == 200
    new_tokens = renewed.json()

    assert_token_invalid(
        real_auth.post("/api/auth/refresh", json={"refreshToken": stolen["refreshToken"]})
    )

    assert_token_invalid(real_auth.get(PROTECTED, headers=bearer(new_tokens["accessToken"])))
    assert_token_invalid(
        real_auth.post("/api/auth/refresh", json={"refreshToken": new_tokens["refreshToken"]})
    )


def test_reusing_a_refresh_token_closes_all_sessions_of_that_user_only(
    real_auth: TestClient,
) -> None:
    laptop = login(real_auth)
    phone = login(real_auth)
    other_user = login(real_auth, IOANA)
    first = real_auth.post("/api/auth/refresh", json={"refreshToken": laptop["refreshToken"]})
    assert first.status_code == 200

    real_auth.post("/api/auth/refresh", json={"refreshToken": laptop["refreshToken"]})

    assert_token_invalid(real_auth.get(PROTECTED, headers=bearer(phone["accessToken"])))
    assert real_auth.get(PROTECTED, headers=bearer(other_user["accessToken"])).status_code == 200


def test_unknown_or_expired_refresh_tokens_close_no_session(
    real_auth: TestClient, db_session: Session
) -> None:
    active = login(real_auth)
    old = login(real_auth)
    db_session.execute(
        update(RefreshToken)
        .where(RefreshToken.token_hash == hash_token(old["refreshToken"]))
        .values(revoked_at=datetime.now(UTC), expires_at=datetime.now(UTC))
    )

    assert_token_invalid(real_auth.post("/api/auth/refresh", json={"refreshToken": "necunoscut"}))
    assert_token_invalid(
        real_auth.post("/api/auth/refresh", json={"refreshToken": old["refreshToken"]})
    )

    assert real_auth.get(PROTECTED, headers=bearer(active["accessToken"])).status_code == 200


def test_refresh_extends_session_by_60_minutes(real_auth: TestClient, db_session: Session) -> None:
    tokens = login(real_auth)

    new = real_auth.post("/api/auth/refresh", json={"refreshToken": tokens["refreshToken"]}).json()

    stored = db_session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(new["refreshToken"]))
    )
    assert stored is not None
    remaining = stored.expires_at - datetime.now(UTC)
    assert timedelta(minutes=59) < remaining <= timedelta(minutes=60)


def test_session_expires_after_60_minutes_without_activity(
    real_auth: TestClient, db_session: Session
) -> None:
    tokens = login(real_auth)
    # 60 de minute fără activitate: token-ul de reînnoire a expirat.
    db_session.execute(
        update(RefreshToken)
        .where(RefreshToken.token_hash == hash_token(tokens["refreshToken"]))
        .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )

    assert_token_invalid(
        real_auth.post("/api/auth/refresh", json={"refreshToken": tokens["refreshToken"]})
    )


def test_refresh_for_deactivated_user_is_rejected_and_session_closed(
    real_auth: TestClient, db_session: Session
) -> None:
    tokens = login(real_auth)
    db_session.execute(update(User).where(User.id == MIHAI_ID).values(is_active=False))

    assert_token_invalid(
        real_auth.post("/api/auth/refresh", json={"refreshToken": tokens["refreshToken"]})
    )

    stored = db_session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(tokens["refreshToken"]))
    )
    assert stored is not None
    assert stored.revoked_at is not None


def test_unknown_refresh_token_is_rejected(real_auth: TestClient) -> None:
    assert_token_invalid(real_auth.post("/api/auth/refresh", json={"refreshToken": "inexistent"}))


@pytest.mark.parametrize("body", [{}, {"refreshToken": ""}, {"refreshToken": "x" * 201}])
def test_invalid_refresh_body_is_rejected(real_auth: TestClient, body: dict[str, str]) -> None:
    response = real_auth.post("/api/auth/refresh", json=body)

    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION_FAILED"


# Logout ---------------------------------------------------------------------------------------


def test_logout_closes_the_session(real_auth: TestClient, db_session: Session) -> None:
    tokens = login(real_auth)

    response = real_auth.post("/api/auth/logout", headers=bearer(tokens["accessToken"]))

    assert response.status_code == 204
    assert response.content == b""
    assert_token_invalid(real_auth.get(PROTECTED, headers=bearer(tokens["accessToken"])))
    assert_token_invalid(
        real_auth.post("/api/auth/refresh", json={"refreshToken": tokens["refreshToken"]})
    )
    stored = db_session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(tokens["refreshToken"]))
    )
    assert stored is not None
    assert stored.revoked_at is not None


def test_logout_closes_only_the_current_session(real_auth: TestClient) -> None:
    laptop = login(real_auth)
    phone = login(real_auth)

    real_auth.post("/api/auth/logout", headers=bearer(laptop["accessToken"]))

    assert real_auth.get(PROTECTED, headers=bearer(phone["accessToken"])).status_code == 200


def test_logout_needs_a_valid_token(real_auth: TestClient) -> None:
    assert_token_invalid(real_auth.post("/api/auth/logout"))
    tokens = login(real_auth)
    assert (
        real_auth.post("/api/auth/logout", headers=bearer(tokens["accessToken"])).status_code
        == 204
    )
    assert_token_invalid(real_auth.post("/api/auth/logout", headers=bearer(tokens["accessToken"])))
