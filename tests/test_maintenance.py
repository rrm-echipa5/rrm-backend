from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.modules.maintenance.models import MaintenanceBlock
from app.modules.notifications.models import Notification

# Datele de test (db/seed.sql).
SYSTEM_ADMIN_ELENA = 1
COORDINATOR_ANDREI = 2  # coordonează echipa 1 (proiectele 1 și 2)
STUDENT_ANA = 3
ADMIN_MIHAI = 4  # utilizatorul implicit; administrează SEM, TEM și Raman
STUDENT_IOANA = 5
ADMIN_VLAD = 7
RAMAN_ID = 12
HPC_ID = 10  # administrată de Vlad
PROJECT_ZNO = 2  # echipa 1
UNKNOWN_ID = 999_999
SEED_BLOCKS = (30, 31)

BASE = f"/api/resources/{RAMAN_ID}/maintenance"
DAY = "2027-03-10"


def at(time: str, day: str = DAY) -> str:
    return f"{day}T{time}:00+02:00"


def body(**overrides: Any) -> dict[str, Any]:
    request = {
        "workType": "CALIBRATION",
        "start": at("08:00"),
        "end": at("18:00"),
        "reason": "Calibrarea laserului de 532 nm.",
    }
    return request | overrides


def add_reservation(
    db_session: Session,
    start: str,
    end: str,
    status: str = "CONFIRMED",
    requester_id: int = STUDENT_ANA,
    resource_id: int = RAMAN_ID,
) -> int:
    reservation_id = db_session.scalar(
        text(
            """
            INSERT INTO reservations (resource_id, requester_id, project_id, start_at, end_at,
                                      purpose, status, approval_flow, check_in_deadline,
                                      check_in_at, check_in_method)
            VALUES (:resource_id, :requester_id, :project_id, :start, :end, 'Spectre de test',
                    :status, 'COORDINATOR',
                    CAST(:start AS timestamptz) + interval '1 minute',
                    CASE WHEN :status = 'IN_PROGRESS' THEN CAST(:start AS timestamptz) END,
                    CASE WHEN :status = 'IN_PROGRESS' THEN 'WEB' END)
            RETURNING id
            """
        ),
        {
            "resource_id": resource_id,
            "requester_id": requester_id,
            "project_id": PROJECT_ZNO,
            "start": start,
            "end": end,
            "status": status,
        },
    )
    return int(reservation_id or 0)


def reservation(db_session: Session, reservation_id: int) -> dict[str, Any]:
    row = (
        db_session.execute(
            text("SELECT status, maintenance_id, cancel_reason FROM reservations WHERE id = :id"),
            {"id": reservation_id},
        )
        .mappings()
        .one()
    )
    return dict(row)


def resource_status(db_session: Session, resource_id: int = RAMAN_ID) -> str:
    return str(
        db_session.scalar(text("SELECT status FROM resources WHERE id = :id"), {"id": resource_id})
    )


def remaining_hours(db_session: Session) -> Decimal:
    return Decimal(
        db_session.scalar(
            text("SELECT remaining_hours FROM project_budgets WHERE id = :id"),
            {"id": PROJECT_ZNO},
        )
        or 0
    )


def notices(db_session: Session, user_id: int, channel: str = "IN_APP") -> list[Notification]:
    return list(
        db_session.scalars(
            select(Notification).where(
                Notification.recipient_id == user_id,
                Notification.channel == channel,
                # Blocările 30 și 31 din datele de test au deja notificările lor.
                Notification.maintenance_id.not_in(SEED_BLOCKS),
            )
        ).all()
    )


def iso(moment: datetime) -> str:
    return moment.isoformat()


# --- KAN-95: previzualizarea -------------------------------------------------------------


def test_preview_of_a_free_interval_has_nothing_affected(client: TestClient) -> None:
    response = client.post(f"{BASE}/preview", json=body())

    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["resource"] == {"id": RAMAN_ID, "name": "Spectrometru Raman"}
    assert preview["affectedReservations"] == []
    assert preview["inProgressReservation"] is None
    assert preview["totalHoursReturned"] == 0


def test_preview_lists_affected_reservations_without_saving(
    client: TestClient, db_session: Session
) -> None:
    confirmed = add_reservation(db_session, at("09:00"), at("11:00"))
    pending = add_reservation(db_session, at("13:00"), at("14:00"), "PENDING", STUDENT_IOANA)
    add_reservation(db_session, at("18:00"), at("19:00"))  # după interval

    response = client.post(f"{BASE}/preview", json=body())

    assert response.status_code == 200, response.text
    affected = response.json()["affectedReservations"]
    assert [(item["id"], item["status"], item["hoursReturned"]) for item in affected] == [
        (confirmed, "CONFIRMED", 2.0),
        (pending, "PENDING", 0.0),
    ]
    assert affected[0]["coordinator"] == {
        "id": COORDINATOR_ANDREI,
        "name": "Andrei Rusu",
        "email": None,
    }
    assert affected[0]["project"] == {"id": PROJECT_ZNO, "title": "Filme subțiri de ZnO"}
    assert response.json()["totalHoursReturned"] == 2.0
    assert reservation(db_session, confirmed)["status"] == "CONFIRMED"
    assert (
        db_session.scalar(select(MaintenanceBlock).where(MaintenanceBlock.resource_id == RAMAN_ID))
        is None
    )


def test_preview_without_end_affects_all_future_reservations(
    client: TestClient, db_session: Session
) -> None:
    later = add_reservation(db_session, "2027-06-01T09:00:00+03:00", "2027-06-01T10:00:00+03:00")

    response = client.post(f"{BASE}/preview", json=body(end=None))

    assert response.status_code == 200, response.text
    assert response.json()["end"] is None
    assert [item["id"] for item in response.json()["affectedReservations"]] == [later]


def test_preview_shows_the_session_in_progress_separately(
    client: TestClient, db_session: Session
) -> None:
    now = datetime.now(UTC)
    session_id = add_reservation(
        db_session, iso(now - timedelta(minutes=30)), iso(now + timedelta(hours=1)), "IN_PROGRESS"
    )

    response = client.post(
        f"{BASE}/preview", json=body(start=iso(now), end=iso(now + timedelta(hours=4)))
    )

    assert response.status_code == 200, response.text
    assert response.json()["inProgressReservation"]["id"] == session_id
    assert response.json()["affectedReservations"] == []


def test_preview_with_end_before_start_returns_400(client: TestClient) -> None:
    response = client.post(f"{BASE}/preview", json=body(end=at("07:00")))

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "end"


def test_preview_in_the_past_returns_422(client: TestClient) -> None:
    response = client.post(
        f"{BASE}/preview",
        json=body(start=at("08:00", "2026-01-05"), end=at("10:00", "2026-01-05")),
    )

    assert response.status_code == 422
    assert response.json()["code"] == "INTERVAL_IN_PAST"


def test_preview_overlapping_a_scheduled_block_returns_409_with_it(
    client: TestClient, db_session: Session
) -> None:
    existing_id = db_session.scalar(
        text(
            """
            INSERT INTO maintenance_blocks (resource_id, work_type, start_at, end_at, reason,
                                            created_by)
            VALUES (:resource_id, 'MAINTENANCE', :start, :end, 'Curățarea opticii.', 4)
            RETURNING id
            """
        ),
        {"resource_id": RAMAN_ID, "start": at("08:00"), "end": at("18:00")},
    )

    response = client.post(f"{BASE}/preview", json=body(start=at("17:00"), end=at("20:00")))

    assert response.status_code == 409
    assert response.json()["code"] == "MAINTENANCE_OVERLAP"
    assert response.json()["existingMaintenance"]["id"] == existing_id
    assert response.json()["existingMaintenance"]["reason"] == "Curățarea opticii."


@pytest.mark.parametrize(
    "missing", [{"workType": None}, {"reason": "ab"}, {"start": "10.03.2027 08:00"}]
)
def test_preview_with_invalid_body_returns_400(
    client: TestClient, missing: dict[str, Any]
) -> None:
    assert client.post(f"{BASE}/preview", json=body(**missing)).status_code == 400


def test_only_the_resource_administrator_can_block_it(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    assert (
        client.post(f"/api/resources/{HPC_ID}/maintenance/preview", json=body()).status_code == 403
    )
    as_user(SYSTEM_ADMIN_ELENA)
    assert client.post(f"{BASE}/preview", json=body()).status_code == 403
    as_user(STUDENT_ANA)
    assert client.post(f"{BASE}/preview", json=body()).status_code == 403


def test_unknown_resource_returns_404(client: TestClient) -> None:
    response = client.post(f"/api/resources/{UNKNOWN_ID}/maintenance/preview", json=body())

    assert response.status_code == 404
