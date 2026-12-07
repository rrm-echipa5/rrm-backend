"""Teste pentru `POST /auth/2fa/verify` (KAN-65)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.auth.models import RefreshToken, TrustedDevice, TwoFactorChallenge
from app.modules.auth.security import hash_token
from app.modules.settings.models import AppSetting
from app.modules.users.models import User

# Secretele din seed.sql au 80 de biți; pyotp avertizează sub 128. Secretele reale se generează
# la activarea verificării în 2 pași (KAN-67/KAN-106), nu aici.
pytestmark = pytest.mark.filterwarnings("ignore::pyotp.exceptions.InsecureSecretWarning")

URL = "/api/auth/2fa/verify"
PASSWORD = "Test-RRM-2026!"  # noqa: S105 - parola publică a datelor de test
ANA = "ana.popescu@student.usv.ro"  # id 3, STUDENT, cu 2 pași
ANA_ID = 3
# Secretele TOTP publice din seed.sql (Ana Popescu, id 3; Andrei Rusu, id 2).
ANA_SECRET = "MFRGGZDFMZTWQ2LK"  # noqa: S105
ANDREI_SECRET = "KRSXG5CTMVRXEZLU"  # noqa: S105
INVALID_CODE = "Codul nu este corect sau a expirat. Autentifică-te din nou dacă a expirat."


def code_at(offset: timedelta = timedelta(0), secret: str = ANA_SECRET) -> str:
    """Codul TOTP de acum (sau decalat cu `offset`)."""
    return pyotp.TOTP(secret).at(datetime.now(UTC) + offset)


def wrong_code() -> str:
    """Un cod de 6 cifre care nu e valabil acum (nici în pașii vecini)."""
    valid = {code_at(timedelta(seconds=s)) for s in (-30, 0, 30)}
    return next(c for c in ("000000", "111111", "222222", "333333") if c not in valid)


def start_login(client: TestClient) -> str:
    """Primul pas pentru Ana; întoarce `challengeId`."""
    body = client.post("/api/auth/login", json={"email": ANA, "password": PASSWORD}).json()
    assert body["status"] == "TWO_FACTOR_REQUIRED"
    return str(body["challengeId"])


def verify(client: TestClient, challenge_id: str, code: str, **extra: Any) -> Any:
    """Trimite codul pentru `challengeId`."""
    return client.post(URL, json={"challengeId": challenge_id, "code": code, **extra})


def add_challenge(db_session: Session, user_id: int, expires_in: timedelta) -> str:
    """Creează direct o cerere de cod, de exemplu una deja expirată."""
    challenge = TwoFactorChallenge(
        id=uuid.uuid4(), user_id=user_id, expires_at=datetime.now(UTC) + expires_in
    )
    db_session.add(challenge)
    db_session.flush()
    return str(challenge.id)


def assert_invalid_code(response: Any) -> None:
    """Răspunsul e 401 `INVALID_CREDENTIALS`, fără token-uri."""
    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["code"] == "INVALID_CREDENTIALS"
    assert body["detail"] == INVALID_CODE
    assert "accessToken" not in body


def challenge_row(db_session: Session, challenge_id: str) -> TwoFactorChallenge | None:
    """Rândul din `two_factor_challenges`, citit din nou din baza de date."""
    db_session.expire_all()
    return db_session.get(TwoFactorChallenge, uuid.UUID(challenge_id))


# Cod corect -------------------------------------------------------------------------------


def test_correct_code_returns_tokens(client: TestClient, db_session: Session) -> None:
    challenge_id = start_login(client)

    response = verify(client, challenge_id, code_at())

    assert response.status_code == 200
    tokens = response.json()
    assert tokens["tokenType"] == "Bearer"
    assert tokens["expiresIn"] == 900
    assert "deviceToken" not in tokens
    settings = get_settings()
    claims = jwt.decode(
        tokens["accessToken"], settings.jwt_secret, algorithms=[settings.jwt_algorithm]
    )
    assert claims["sub"] == str(ANA_ID)
    assert claims["role"] == "STUDENT"
    saved = db_session.scalars(select(RefreshToken).where(RefreshToken.user_id == ANA_ID)).all()
    assert [row.token_hash for row in saved] == [hash_token(tokens["refreshToken"])]


def test_challenge_can_be_used_only_once(client: TestClient, db_session: Session) -> None:
    challenge_id = start_login(client)
    code = code_at()
    assert verify(client, challenge_id, code).status_code == 200

    assert challenge_row(db_session, challenge_id) is None
    assert_invalid_code(verify(client, challenge_id, code))


def test_code_from_previous_step_is_accepted(client: TestClient) -> None:
    challenge_id = start_login(client)

    response = verify(client, challenge_id, code_at(timedelta(seconds=-30)))

    assert response.status_code == 200


def test_code_older_than_one_step_is_rejected(client: TestClient) -> None:
    challenge_id = start_login(client)
    old = code_at(timedelta(seconds=-90))
    if old in {code_at(timedelta(seconds=s)) for s in (-30, 0, 30)}:
        pytest.skip("Codul vechi coincide întâmplător cu unul valabil.")

    assert_invalid_code(verify(client, challenge_id, old))


def test_code_of_another_user_is_rejected(client: TestClient) -> None:
    challenge_id = start_login(client)

    assert_invalid_code(verify(client, challenge_id, code_at(secret=ANDREI_SECRET)))


# Dispozitiv memorat -----------------------------------------------------------------------


def test_remember_device_returns_device_token(client: TestClient, db_session: Session) -> None:
    challenge_id = start_login(client)

    tokens = verify(client, challenge_id, code_at(), rememberDevice=True).json()

    device_token = tokens["deviceToken"]
    device = db_session.scalar(select(TrustedDevice).where(TrustedDevice.user_id == ANA_ID))
    assert device is not None
    assert device.token_hash == hash_token(device_token)
    remaining = device.expires_at - datetime.now(UTC)
    assert timedelta(days=4, hours=23) < remaining <= timedelta(days=5)


def test_remembered_device_logs_in_without_code(client: TestClient) -> None:
    challenge_id = start_login(client)
    device_token = verify(client, challenge_id, code_at(), rememberDevice=True).json()[
        "deviceToken"
    ]

    body = client.post(
        "/api/auth/login",
        json={"email": ANA, "password": PASSWORD, "deviceToken": device_token},
    ).json()

    assert body["status"] == "AUTHENTICATED"
    assert body["tokens"]["refreshToken"]


def test_trusted_device_days_follow_global_setting(
    client: TestClient, db_session: Session
) -> None:
    db_session.execute(
        update(AppSetting).where(AppSetting.key == "auth.trustedDeviceDays").values(value=2)
    )
    challenge_id = start_login(client)

    verify(client, challenge_id, code_at(), rememberDevice=True)

    device = db_session.scalar(select(TrustedDevice).where(TrustedDevice.user_id == ANA_ID))
    assert device is not None
    assert device.expires_at - datetime.now(UTC) <= timedelta(days=2)


def test_device_is_not_remembered_without_flag(client: TestClient, db_session: Session) -> None:
    verify(client, start_login(client), code_at())

    assert db_session.scalars(select(TrustedDevice)).all() == []


# Cod greșit, challenge expirat ---------------------------------------------------------------


def test_wrong_code_counts_attempt_and_keeps_challenge(
    client: TestClient, db_session: Session
) -> None:
    challenge_id = start_login(client)

    assert_invalid_code(verify(client, challenge_id, wrong_code()))

    challenge = challenge_row(db_session, challenge_id)
    assert challenge is not None
    assert challenge.attempts == 1
    assert db_session.scalars(select(RefreshToken)).all() == []
    # Cu un cod corect se poate continua.
    assert verify(client, challenge_id, code_at()).status_code == 200


def test_fifth_wrong_code_discards_challenge(client: TestClient, db_session: Session) -> None:
    challenge_id = start_login(client)
    for _ in range(4):
        assert_invalid_code(verify(client, challenge_id, wrong_code()))
    assert challenge_row(db_session, challenge_id) is not None

    assert_invalid_code(verify(client, challenge_id, wrong_code()))

    assert challenge_row(db_session, challenge_id) is None
    assert_invalid_code(verify(client, challenge_id, code_at()))


def test_expired_challenge_is_rejected_and_removed(
    client: TestClient, db_session: Session
) -> None:
    challenge_id = add_challenge(db_session, ANA_ID, timedelta(seconds=-1))

    assert_invalid_code(verify(client, challenge_id, code_at()))

    assert challenge_row(db_session, challenge_id) is None


def test_unknown_challenge_is_rejected(client: TestClient) -> None:
    assert_invalid_code(verify(client, str(uuid.uuid4()), code_at()))


def test_inactive_user_cannot_finish_login(client: TestClient, db_session: Session) -> None:
    challenge_id = start_login(client)
    db_session.execute(update(User).where(User.id == ANA_ID).values(is_active=False))

    assert_invalid_code(verify(client, challenge_id, code_at()))


# Validare ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"challengeId": str(uuid.uuid4()), "code": "12345"}, "code"),
        ({"challengeId": str(uuid.uuid4()), "code": "1234567"}, "code"),
        ({"challengeId": str(uuid.uuid4()), "code": "12a456"}, "code"),
        ({"challengeId": "nu-e-uuid", "code": "123456"}, "challengeId"),
        ({"code": "123456"}, "challengeId"),
        ({"challengeId": str(uuid.uuid4())}, "code"),
    ],
)
def test_invalid_body_is_rejected(client: TestClient, payload: dict[str, str], field: str) -> None:
    response = client.post(URL, json=payload)

    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "VALIDATION_FAILED"
    assert [error["field"] for error in body["errors"]] == [field]
