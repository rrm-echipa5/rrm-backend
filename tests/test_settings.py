"""Teste pentru setările globale: `GET /settings`, `PUT /settings/{settingKey}` (KAN-107)."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from app.modules.settings.models import AppSetting
from app.modules.settings.store import SettingsStore

SETTINGS = "/api/settings"
ELENA, ANDREI, ANA, MIHAI = 1, 2, 3, 4
KEYS = [
    "auth.accessTokenMinutes",
    "auth.trustedDeviceDays",
    "calendar.maxRangeDays",
    "notifications.emailRetryMinutes",
    "reminders.hoursBefore",
    "reservations.maxAdvanceDays",
]


@pytest.fixture
def admin(client: TestClient, as_user: Callable[[int], None]) -> TestClient:
    """Clientul în numele Elenei Marin (`SYSTEM_ADMIN`)."""
    as_user(ELENA)
    return client


def setting(client: TestClient, key: str) -> dict[str, Any]:
    return next(item for item in client.get(SETTINGS).json() if item["key"] == key)


# GET /settings --------------------------------------------------------------------------------


def test_admin_lists_seed_settings(admin: TestClient) -> None:
    response = admin.get(SETTINGS)

    assert response.status_code == 200
    body = response.json()
    assert [item["key"] for item in body] == KEYS
    values = {item["key"]: item["value"] for item in body}
    assert values["reminders.hoursBefore"] == [24, 1]
    assert values["auth.accessTokenMinutes"] == 15
    assert body[0]["updatedBy"] == {"id": ELENA, "name": "Elena Marin", "email": None}
    assert "updatedAt" in body[0]


@pytest.mark.parametrize("user_id", [ANDREI, ANA, MIHAI])
def test_other_roles_cannot_read_settings(
    client: TestClient, as_user: Callable[[int], None], user_id: int
) -> None:
    as_user(user_id)

    response = client.get(SETTINGS)

    assert response.status_code == 403
    assert response.json()["code"] == "ACCESS_DENIED"


def test_settings_need_token(real_auth: TestClient) -> None:
    assert real_auth.get(SETTINGS).status_code == 401
    assert real_auth.put(f"{SETTINGS}/calendar.maxRangeDays", json={"value": 7}).status_code == 401


# PUT /settings/{settingKey} -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("reminders.hoursBefore", [24, 2]),
        ("notifications.emailRetryMinutes", [1]),
        ("auth.trustedDeviceDays", 7),
        ("auth.accessTokenMinutes", 30),
        ("calendar.maxRangeDays", 62),
    ],
)
def test_changed_setting_is_listed(admin: TestClient, key: str, value: Any) -> None:
    before = datetime.now(UTC)

    response = admin.put(f"{SETTINGS}/{key}", json={"value": value})

    assert response.status_code == 200
    assert response.json()["value"] == value
    listed = setting(admin, key)
    assert listed["value"] == value
    assert datetime.fromisoformat(listed["updatedAt"]) >= before - timedelta(seconds=1)


def test_update_records_the_admin(admin: TestClient, db_session: Session) -> None:
    db_session.execute(update(AppSetting).values(updated_by=None))

    response = admin.put(f"{SETTINGS}/calendar.maxRangeDays", json={"value": 14})

    assert response.json()["updatedBy"]["id"] == ELENA
    stored = db_session.get(AppSetting, "calendar.maxRangeDays")
    assert stored is not None
    assert stored.updated_by == ELENA


def test_missing_row_is_created(admin: TestClient, db_session: Session) -> None:
    db_session.execute(delete(AppSetting).where(AppSetting.key == "calendar.maxRangeDays"))

    response = admin.put(f"{SETTINGS}/calendar.maxRangeDays", json={"value": 10})

    assert response.status_code == 200
    assert setting(admin, "calendar.maxRangeDays")["value"] == 10


@pytest.mark.parametrize(
    ("key", "value"),
    [
        # Listele.
        ("reminders.hoursBefore", 24),
        ("reminders.hoursBefore", []),
        ("reminders.hoursBefore", [24, 0]),
        ("reminders.hoursBefore", [24, -1]),
        ("reminders.hoursBefore", [24, "1"]),
        ("reminders.hoursBefore", [24, 1.5]),
        ("notifications.emailRetryMinutes", [True]),
        # Numerele.
        ("auth.accessTokenMinutes", [15]),
        ("auth.accessTokenMinutes", 0),
        ("auth.accessTokenMinutes", -5),
        ("auth.accessTokenMinutes", "15"),
        ("auth.accessTokenMinutes", 15.5),
        ("auth.trustedDeviceDays", True),
        ("calendar.maxRangeDays", None),
        ("calendar.maxRangeDays", {"days": 31}),
    ],
)
def test_invalid_values_are_400(admin: TestClient, key: str, value: Any) -> None:
    response = admin.put(f"{SETTINGS}/{key}", json={"value": value})

    assert response.status_code == 400
    assert "value" in {error["field"] for error in response.json()["errors"]}
    assert setting(admin, key)["value"] != value


def test_body_without_value_is_400(admin: TestClient) -> None:
    assert admin.put(f"{SETTINGS}/calendar.maxRangeDays", json={}).status_code == 400


def test_unknown_key_is_404(admin: TestClient) -> None:
    response = admin.put(f"{SETTINGS}/calendar.minRangeDays", json={"value": 1})

    assert response.status_code == 404


@pytest.mark.parametrize("user_id", [ANDREI, ANA, MIHAI])
def test_other_roles_cannot_change_settings(
    client: TestClient, as_user: Callable[[int], None], user_id: int
) -> None:
    as_user(user_id)

    response = client.put(f"{SETTINGS}/calendar.maxRangeDays", json={"value": 365})

    assert response.status_code == 403


# Serviciul comun și modulele care îl folosesc -------------------------------------------------


def test_store_falls_back_to_seed_values(db_session: Session) -> None:
    db_session.execute(delete(AppSetting))
    store = SettingsStore(db_session)

    assert store.positive_int("calendar.maxRangeDays") == 31
    assert store.positive_int("auth.accessTokenMinutes", 20) == 20
    assert store.positive_int_list("reminders.hoursBefore") == [24, 1]
    assert store.positive_int_list("notifications.emailRetryMinutes") == [5, 15, 60]


def test_store_ignores_invalid_stored_values(db_session: Session) -> None:
    db_session.execute(
        update(AppSetting).where(AppSetting.key == "calendar.maxRangeDays").values(value=0)
    )
    db_session.execute(
        update(AppSetting).where(AppSetting.key == "reminders.hoursBefore").values(value=[])
    )
    store = SettingsStore(db_session)

    assert store.positive_int("calendar.maxRangeDays") == 31
    assert store.positive_int_list("reminders.hoursBefore") == [24, 1]


def test_store_reads_changed_values(admin: TestClient, db_session: Session) -> None:
    admin.put(f"{SETTINGS}/reminders.hoursBefore", json={"value": [48, 2]})

    assert SettingsStore(db_session).positive_int_list("reminders.hoursBefore") == [48, 2]


def test_calendar_uses_the_max_range_setting(admin: TestClient) -> None:
    url = "/api/resources/7/calendar"
    ten_days = {"start": "2026-11-09T00:00:00+02:00", "end": "2026-11-19T00:00:00+02:00"}
    assert admin.get(url, params=ten_days).status_code == 200

    admin.put(f"{SETTINGS}/calendar.maxRangeDays", json={"value": 7})
    response = admin.get(url, params=ten_days)

    assert response.status_code == 400
    assert response.json()["errors"][0]["message"] == "Intervalul poate avea cel mult 7 de zile."


def test_login_uses_the_access_token_setting(admin: TestClient) -> None:
    admin.put(f"{SETTINGS}/auth.accessTokenMinutes", json={"value": 30})

    login = admin.post(
        "/api/auth/login", json={"email": "mihai.ionescu@usv.ro", "password": "Test-RRM-2026!"}
    )

    assert login.json()["tokens"]["expiresIn"] == 30 * 60


def test_saved_setting_is_committed(admin: TestClient, db_session: Session) -> None:
    # `rollback()` anulează doar ce serviciul nu a confirmat; fără commit, valoarea s-ar pierde.
    admin.put(f"{SETTINGS}/calendar.maxRangeDays", json={"value": 14})

    db_session.rollback()
    row = db_session.get(AppSetting, "calendar.maxRangeDays")
    assert row is not None
    assert row.value == 14
