"""Teste pentru `POST /auth/login` (KAN-64)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.auth.models import RefreshToken, TrustedDevice, TwoFactorChallenge
from app.modules.auth.security import hash_token
from app.modules.settings.models import AppSetting
from app.modules.users.models import User

URL = "/api/auth/login"
# Parola tuturor conturilor din seed.sql.
PASSWORD = "Test-RRM-2026!"  # noqa: S105 - parola publică a datelor de test
MIHAI = "mihai.ionescu@usv.ro"  # id 4, RESOURCE_ADMIN, fără 2 pași
ANA = "ana.popescu@student.usv.ro"  # id 3, STUDENT, cu 2 pași
ANA_ID = 3
MIHAI_ID = 4
RADU_ID = 6


def login(client: TestClient, email: str, password: str = PASSWORD, **extra: Any) -> Any:
    """Trimite cererea de login și întoarce răspunsul."""
    return client.post(URL, json={"email": email, "password": password, **extra})


def add_trusted_device(
    db_session: Session, user_id: int, token: str, expires_in: timedelta = timedelta(days=5)
) -> None:
    """Memorează un dispozitiv pentru utilizator, ca după o verificare în 2 pași."""
    db_session.add(
        TrustedDevice(
            user_id=user_id,
            token_hash=hash_token(token),
            expires_at=datetime.now(UTC) + expires_in,
        )
    )
    db_session.flush()


def assert_invalid_credentials(response: Any) -> None:
    """Răspunsul e 401 `INVALID_CREDENTIALS`, cu același mesaj în toate cazurile."""
    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["code"] == "INVALID_CREDENTIALS"
    assert body["detail"] == "E-mailul sau parola nu sunt corecte."
    assert "tokens" not in body


# Login reușit, fără verificare în 2 pași ------------------------------------------------------


def test_login_without_two_factor_returns_tokens(client: TestClient) -> None:
    response = login(client, MIHAI)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "AUTHENTICATED"
    assert "challengeId" not in body
    tokens = body["tokens"]
    assert tokens["tokenType"] == "Bearer"
    assert tokens["expiresIn"] == 900
    assert tokens["refreshToken"]
    assert "deviceToken" not in tokens


def test_access_token_contains_user_and_role_and_lasts_15_minutes(client: TestClient) -> None:
    settings = get_settings()
    tokens = login(client, MIHAI).json()["tokens"]

    claims = jwt.decode(
        tokens["accessToken"], settings.jwt_secret, algorithms=[settings.jwt_algorithm]
    )
    assert claims["sub"] == str(MIHAI_ID)
    assert claims["role"] == "RESOURCE_ADMIN"
    assert claims["exp"] - claims["iat"] == 15 * 60
    # Sesiunea din token este token-ul de reînnoire salvat la login (KAN-66).
    assert int(claims["sid"]) > 0


def test_access_token_is_rejected_with_another_secret(client: TestClient) -> None:
    tokens = login(client, MIHAI).json()["tokens"]

    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(tokens["accessToken"], "alta-cheie-" * 4, algorithms=["HS256"])


def test_refresh_token_is_saved_only_as_hash(client: TestClient, db_session: Session) -> None:
    refresh_token = login(client, MIHAI).json()["tokens"]["refreshToken"]

    saved = db_session.scalars(select(RefreshToken).where(RefreshToken.user_id == MIHAI_ID)).all()
    assert len(saved) == 1
    assert saved[0].token_hash == hash_token(refresh_token)
    assert saved[0].token_hash != refresh_token
    assert saved[0].revoked_at is None
    # Sesiunea expiră după 60 de minute fără activitate (KAN-66).
    remaining = saved[0].expires_at - datetime.now(UTC)
    assert timedelta(minutes=59) < remaining <= timedelta(minutes=60)


def test_each_login_gets_a_new_refresh_token(client: TestClient) -> None:
    first = login(client, MIHAI).json()["tokens"]["refreshToken"]
    second = login(client, MIHAI).json()["tokens"]["refreshToken"]

    assert first != second


def test_email_is_case_insensitive(client: TestClient) -> None:
    response = login(client, "Mihai.IONESCU@usv.ro")

    assert response.status_code == 200
    assert response.json()["status"] == "AUTHENTICATED"


def test_access_token_lifetime_follows_global_setting(
    client: TestClient, db_session: Session
) -> None:
    db_session.execute(
        update(AppSetting).where(AppSetting.key == "auth.accessTokenMinutes").values(value=30)
    )

    tokens = login(client, MIHAI).json()["tokens"]

    assert tokens["expiresIn"] == 1800


def test_outdated_password_hash_is_upgraded(client: TestClient, db_session: Session) -> None:
    weak_hash = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash(PASSWORD)
    db_session.execute(update(User).where(User.id == RADU_ID).values(password_hash=weak_hash))

    response = login(client, "radu.stan@usv.ro")

    assert response.status_code == 200
    new_hash = db_session.scalar(select(User.password_hash).where(User.id == RADU_ID))
    assert new_hash != weak_hash
    assert new_hash is not None
    assert new_hash.startswith("$argon2id$")


# Date greșite ------------------------------------------------------------------------------


def test_wrong_password_is_rejected(client: TestClient, db_session: Session) -> None:
    response = login(client, MIHAI, "Parola-Gresita-1")

    assert_invalid_credentials(response)
    assert db_session.scalars(select(RefreshToken)).all() == []


def test_unknown_email_gets_same_answer_as_wrong_password(client: TestClient) -> None:
    unknown = login(client, "nimeni@usv.ro").json()
    wrong_password = login(client, MIHAI, "Parola-Gresita-1").json()

    assert_invalid_credentials(login(client, "nimeni@usv.ro"))
    assert unknown["detail"] == wrong_password["detail"]
    assert unknown["title"] == wrong_password["title"]


def test_inactive_user_cannot_log_in(client: TestClient, db_session: Session) -> None:
    db_session.execute(update(User).where(User.id == MIHAI_ID).values(is_active=False))

    assert_invalid_credentials(login(client, MIHAI))


# Verificarea în 2 pași ---------------------------------------------------------------------


def test_two_factor_user_gets_challenge(client: TestClient, db_session: Session) -> None:
    response = login(client, ANA)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "TWO_FACTOR_REQUIRED"
    assert "tokens" not in body
    challenge = db_session.get(TwoFactorChallenge, uuid.UUID(body["challengeId"]))
    assert challenge is not None
    assert challenge.user_id == ANA_ID
    assert challenge.attempts == 0
    remaining = challenge.expires_at - datetime.now(UTC)
    assert timedelta(minutes=4) < remaining <= timedelta(minutes=5)
    # Token-urile se dau abia după codul din 2 pași (KAN-65).
    assert db_session.scalars(select(RefreshToken)).all() == []


def test_two_factor_user_with_wrong_password_gets_no_challenge(
    client: TestClient, db_session: Session
) -> None:
    assert_invalid_credentials(login(client, ANA, "Parola-Gresita-1"))
    assert db_session.scalars(select(TwoFactorChallenge)).all() == []


def test_trusted_device_skips_second_step(client: TestClient, db_session: Session) -> None:
    add_trusted_device(db_session, ANA_ID, "dispozitiv-ana")

    response = login(client, ANA, deviceToken="dispozitiv-ana")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "AUTHENTICATED"
    assert body["tokens"]["refreshToken"]


def test_expired_trusted_device_asks_for_code(client: TestClient, db_session: Session) -> None:
    add_trusted_device(db_session, ANA_ID, "dispozitiv-vechi", expires_in=timedelta(minutes=-1))

    body = login(client, ANA, deviceToken="dispozitiv-vechi").json()

    assert body["status"] == "TWO_FACTOR_REQUIRED"


def test_device_of_another_user_is_not_trusted(client: TestClient, db_session: Session) -> None:
    add_trusted_device(db_session, MIHAI_ID, "dispozitiv-mihai")

    body = login(client, ANA, deviceToken="dispozitiv-mihai").json()

    assert body["status"] == "TWO_FACTOR_REQUIRED"


def test_unknown_device_token_asks_for_code(client: TestClient) -> None:
    body = login(client, ANA, deviceToken="inexistent").json()

    assert body["status"] == "TWO_FACTOR_REQUIRED"


# Validare -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"password": PASSWORD}, "email"),
        ({"email": MIHAI}, "password"),
        ({"email": "fara-arond", "password": PASSWORD}, "email"),
        ({"email": MIHAI, "password": "scurta"}, "password"),
        ({"email": MIHAI, "password": "x" * 129}, "password"),
    ],
)
def test_invalid_body_is_rejected(client: TestClient, payload: dict[str, str], field: str) -> None:
    response = client.post(URL, json=payload)

    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "VALIDATION_FAILED"
    assert [error["field"] for error in body["errors"]] == [field]


def test_login_needs_no_bearer_token(client: TestClient) -> None:
    response = client.post(
        URL,
        json={"email": MIHAI, "password": PASSWORD},
        headers={"Authorization": "Bearer invalid"},
    )

    assert response.status_code == 200
