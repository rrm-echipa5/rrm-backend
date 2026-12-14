"""Teste pentru limitarea încercărilor de login greșite (KAN-228)."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.modules.auth.limiter import LoginLimiter

URL = "/api/auth/login"
PASSWORD = "Test-RRM-2026!"  # noqa: S105 - parola publică a datelor de test
MIHAI = "mihai.ionescu@usv.ro"  # fără verificarea în 2 pași
VLAD = "vlad.popa@usv.ro"  # fără verificarea în 2 pași
T0 = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


def fail(client: TestClient, email: str, times: int) -> None:
    for _ in range(times):
        assert client.post(URL, json={"email": email, "password": "gresit-123"}).status_code == 401


def login(
    client: TestClient, email: str, password: str = PASSWORD
) -> tuple[int, dict[str, Any], str | None]:
    response = client.post(URL, json={"email": email, "password": password})
    return response.status_code, response.json(), response.headers.get("Retry-After")


# Prin API --------------------------------------------------------------------------------------


def test_sixth_wrong_attempt_is_refused_with_retry_after(client: TestClient) -> None:
    fail(client, MIHAI, 5)

    response = client.post(URL, json={"email": MIHAI, "password": "gresit-123"})

    assert response.status_code == 429
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"] == "TOO_MANY_ATTEMPTS"
    assert 1 <= int(response.headers["Retry-After"]) <= 15 * 60


def test_correct_password_is_refused_while_locked(client: TestClient) -> None:
    fail(client, MIHAI, 5)

    status, body, _ = login(client, MIHAI)

    assert status == 429
    assert "tokens" not in body


def test_unknown_email_is_limited_with_the_same_answer(client: TestClient) -> None:
    fail(client, MIHAI, 5)
    fail(client, "nu.exista@usv.ro", 5)

    known = login(client, MIHAI, "gresit-123")
    unknown = login(client, "nu.exista@usv.ro", "gresit-123")

    assert known[0] == unknown[0] == 429
    assert known[1]["detail"] == unknown[1]["detail"]


def test_four_wrong_attempts_are_still_allowed(client: TestClient) -> None:
    fail(client, MIHAI, 4)

    status, body, _ = login(client, MIHAI)

    assert status == 200
    assert body["status"] == "AUTHENTICATED"


def test_successful_login_resets_the_email_counter(client: TestClient) -> None:
    fail(client, MIHAI, 4)
    assert login(client, MIHAI)[0] == 200

    fail(client, MIHAI, 4)

    assert login(client, MIHAI)[0] == 200


def test_email_spelling_does_not_bypass_the_limit(client: TestClient) -> None:
    for email in [MIHAI, MIHAI.upper(), "Mihai.Ionescu@usv.ro", "Mihai.Ionescu@USV.ro", MIHAI]:
        client.post(URL, json={"email": email, "password": "gresit-123"})

    assert login(client, MIHAI)[0] == 429


def test_limit_on_one_account_does_not_block_another(client: TestClient) -> None:
    fail(client, MIHAI, 5)

    assert login(client, VLAD)[0] == 200


def test_same_ip_is_limited_after_twenty_failures(client: TestClient) -> None:
    for index in range(20):
        client.post(URL, json={"email": f"cont{index}@usv.ro", "password": "gresit-123"})

    status, body, retry_after = login(client, VLAD)

    assert status == 429
    assert body["code"] == "TOO_MANY_ATTEMPTS"
    assert retry_after is not None


# Limitatorul, cu timpul controlat ------------------------------------------------------------


@pytest.fixture
def limiter() -> LoginLimiter:
    return LoginLimiter(max_per_email=5, max_per_ip=20, window=timedelta(minutes=15))


def test_retry_after_counts_from_the_failure_that_reached_the_limit(limiter: LoginLimiter) -> None:
    for minute in range(5):
        limiter.record_failure(MIHAI, "10.0.0.1", T0 + timedelta(minutes=minute))

    # Al cincilea eșec (minutul 4) iese din fereastră la minutul 19; primul, la minutul 15.
    assert limiter.retry_after(MIHAI, "10.0.0.1", T0 + timedelta(minutes=5)) == 10 * 60


def test_failures_leave_the_window(limiter: LoginLimiter) -> None:
    for _ in range(5):
        limiter.record_failure(MIHAI, None, T0)

    assert limiter.retry_after(MIHAI, None, T0 + timedelta(minutes=14, seconds=59)) == 1
    assert limiter.retry_after(MIHAI, None, T0 + timedelta(minutes=15)) is None


def test_limit_with_more_failures_waits_for_the_right_one(limiter: LoginLimiter) -> None:
    for minute in range(7):
        limiter.record_failure(MIHAI, None, T0 + timedelta(minutes=minute))

    # Ultimele 5 eșecuri sunt la minutele 2-6; limita se eliberează când iese cel de la minutul 2.
    assert limiter.retry_after(MIHAI, None, T0 + timedelta(minutes=7)) == 10 * 60


def test_without_ip_only_the_email_is_counted(limiter: LoginLimiter) -> None:
    for index in range(25):
        limiter.record_failure(f"cont{index}@usv.ro", None, T0)

    assert limiter.retry_after(MIHAI, None, T0) is None


def test_reset_keeps_the_ip_counter(limiter: LoginLimiter) -> None:
    for index in range(20):
        limiter.record_failure(f"cont{index}@usv.ro", "10.0.0.1", T0)
    limiter.reset("cont0@usv.ro", "10.0.0.1")

    assert limiter.retry_after("cont0@usv.ro", "10.0.0.2", T0) is None
    assert limiter.retry_after(MIHAI, "10.0.0.1", T0) == 15 * 60


def test_retry_after_waits_for_the_longest_block(limiter: LoginLimiter) -> None:
    # IP-ul atinge limita la minutul 0 (se eliberează la 15), e-mailul la minutul 10 (la 25).
    for index in range(20):
        limiter.record_failure(f"cont{index}@usv.ro", "10.0.0.1", T0)
    for _ in range(5):
        limiter.record_failure(MIHAI, "10.0.0.1", T0 + timedelta(minutes=10))

    assert limiter.retry_after(MIHAI, "10.0.0.1", T0 + timedelta(minutes=11)) == 14 * 60


def test_a_locked_account_still_works_from_another_address(limiter: LoginLimiter) -> None:
    for _ in range(5):
        limiter.record_failure(MIHAI, "10.0.0.66", T0)

    assert limiter.retry_after(MIHAI, "10.0.0.66", T0) == 15 * 60
    assert limiter.retry_after(MIHAI, "10.0.0.7", T0) is None
    assert limiter.retry_after(MIHAI.upper(), "10.0.0.7", T0) is None


def test_reset_clears_only_the_address_that_logged_in(limiter: LoginLimiter) -> None:
    for ip in ("10.0.0.1", "10.0.0.2"):
        for _ in range(5):
            limiter.record_failure(MIHAI, ip, T0)
    limiter.reset(MIHAI, "10.0.0.1")

    assert limiter.retry_after(MIHAI, "10.0.0.1", T0) is None
    assert limiter.retry_after(MIHAI, "10.0.0.2", T0) == 15 * 60


def test_checking_does_not_keep_unknown_emails_in_memory(limiter: LoginLimiter) -> None:
    for index in range(50):
        limiter.retry_after(f"cont{index}@usv.ro", "10.0.0.1", T0)

    assert limiter.tracked_keys() == 0


def test_expired_failures_are_removed_from_memory(limiter: LoginLimiter) -> None:
    limiter.record_failure(MIHAI, "10.0.0.1", T0)
    assert limiter.tracked_keys() == 2

    limiter.retry_after(MIHAI, "10.0.0.1", T0 + timedelta(minutes=15))

    assert limiter.tracked_keys() == 0
