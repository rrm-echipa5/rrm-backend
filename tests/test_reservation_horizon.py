"""Cât de departe în viitor se poate cere o rezervare: `reservations.maxAdvanceDays` (KAN-244)."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.modules.settings.models import AppSetting
from tests.test_reservation_create import HPC_ID, PROJECT_ZNO, STUDENT_ANA, assert_problem

SETTING = "reservations.maxAdvanceDays"


def hpc_request(client: TestClient, start: datetime) -> Any:
    return client.post(
        "/api/reservations",
        json={
            "resourceId": HPC_ID,
            "projectId": PROJECT_ZNO,
            "start": start.isoformat(),
            "end": (start + timedelta(hours=1)).isoformat(),
            "purpose": "Simulări pe clusterul HPC.",
        },
    )


def days_from_now(days: int) -> datetime:
    return (datetime.now(UTC) + timedelta(days=days)).replace(
        hour=8, minute=0, second=0, microsecond=0
    )


def test_requests_beyond_the_limit_are_rejected(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)
    for year in (2100, 9999):
        response = hpc_request(client, datetime(year, 1, 1, 10, tzinfo=UTC))
        assert_problem(response, 422, "INTERVAL_TOO_FAR")
    detail = response.json()["detail"]
    assert detail.startswith("Rezervările se pot face cu cel mult 365 de zile înainte")


def test_requests_within_the_limit_are_accepted(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)
    assert hpc_request(client, days_from_now(30)).status_code == 201


def test_the_limit_comes_from_the_global_setting(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    db_session.execute(update(AppSetting).where(AppSetting.key == SETTING).values(value=14))
    as_user(STUDENT_ANA)

    too_far = hpc_request(client, days_from_now(20))
    allowed = hpc_request(client, days_from_now(10))

    assert_problem(too_far, 422, "INTERVAL_TOO_FAR")
    assert allowed.status_code == 201
