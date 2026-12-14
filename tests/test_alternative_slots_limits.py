"""Sloturile alternative pentru intervale de la marginea calendarului (KAN-245)."""

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_alternative_slots import STUDENT_ANA, URL

HPC_ID = 10  # flux AUTO, fără certificare, 60-720 min, fără pauză
PROJECT_ZNO = 2

LAST_DAY = ("9999-12-31T10:00:00Z", "9999-12-31T11:00:00Z")
FIRST_DAY = ("0001-01-01T10:00:00Z", "0001-01-01T11:00:00Z")


def reservation(start: str, end: str) -> dict[str, Any]:
    return {
        "resourceId": HPC_ID,
        "projectId": PROJECT_ZNO,
        "start": start,
        "end": end,
        "purpose": "Simulări pe clusterul HPC.",
    }


@pytest.mark.parametrize("interval", [LAST_DAY, FIRST_DAY])
def test_slots_near_the_calendar_limits_do_not_fail(
    client: TestClient, as_user: Callable[[int], None], interval: tuple[str, str]
) -> None:
    as_user(STUDENT_ANA)
    start, end = interval

    response = client.get(URL, params={"resourceId": HPC_ID, "start": start, "end": end})

    assert response.status_code == 200, response.text


def test_last_day_slots_stay_inside_the_calendar(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)
    start, end = LAST_DAY

    response = client.get(URL, params={"resourceId": HPC_ID, "start": start, "end": end})

    slots = response.json()
    assert slots
    assert all(slot["end"] <= "9999-12-31T23:59:59.999999Z" for slot in slots)


def test_a_conflict_on_the_last_day_is_not_a_server_error(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    db_session.execute(
        text(
            """
            INSERT INTO reservations (resource_id, requester_id, project_id, start_at, end_at,
                                      purpose, status, approval_flow, check_in_deadline)
            VALUES (:resource_id, 5, 2, '9999-12-31 10:00Z', '9999-12-31 11:00Z',
                    'Rezervare existentă', 'CONFIRMED', 'AUTO', '9999-12-31 10:15Z')
            """
        ),
        {"resource_id": HPC_ID},
    )
    as_user(STUDENT_ANA)

    response = client.post(
        "/api/reservations", json=reservation("9999-12-31T10:30:00Z", "9999-12-31T11:30:00Z")
    )

    # 409 cu sloturile alternative; cu limita `reservations.maxAdvanceDays` (KAN-244), cererea
    # se oprește înainte, cu 422. Important e că nu mai e 500.
    assert response.status_code in {409, 422}, response.text
    assert response.json()["code"] in {"SLOT_UNAVAILABLE", "INTERVAL_TOO_FAR"}
