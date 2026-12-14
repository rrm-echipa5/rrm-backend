"""Un cod TOTP acceptat o dată nu mai este acceptat (RFC 6238, secțiunea 5.2; KAN-246)."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.users.models import User
from tests.test_auth_two_factor import (
    ANA_ID,
    assert_invalid_code,
    code_at,
    start_login,
    verify,
)

pytestmark = pytest.mark.filterwarnings("ignore::pyotp.exceptions.InsecureSecretWarning")


def test_the_same_code_does_not_open_a_second_session(client: TestClient) -> None:
    code = code_at()
    assert verify(client, start_login(client), code).status_code == 200

    assert_invalid_code(verify(client, start_login(client), code))


def test_an_older_code_is_refused_after_a_newer_one(client: TestClient) -> None:
    assert verify(client, start_login(client), code_at()).status_code == 200

    assert_invalid_code(verify(client, start_login(client), code_at(timedelta(seconds=-30))))


def test_the_next_code_is_still_accepted(client: TestClient) -> None:
    assert verify(client, start_login(client), code_at(timedelta(seconds=-30))).status_code == 200

    assert verify(client, start_login(client), code_at()).status_code == 200


def test_the_last_accepted_step_is_saved(client: TestClient, db_session: Session) -> None:
    code = code_at()
    assert verify(client, start_login(client), code).status_code == 200
    challenge_id = start_login(client)

    assert_invalid_code(verify(client, challenge_id, code))

    user = db_session.get(User, ANA_ID)
    assert user is not None
    assert user.totp_last_step is not None
