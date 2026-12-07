from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.reservations.repository import ReservationRepository

# Utilizatorii, resursele și proiectele din datele de test (db/seed.sql).
COORDINATOR_ANDREI = 2  # coordonează echipa 1, certificat nivel 3 pe SEM
STUDENT_ANA = 3  # echipa 1; certificată pe SEM (nivel 2) și Raman (nivel 1) până la 2027-10-31
STUDENT_IOANA = 5  # echipele 1 și 2; certificată pe SEM nivel 1, fără certificare pe Raman
COORDINATOR_RADU = 6  # RESEARCHER, coordonează echipa 2 (proiectul 3)
SEM_ID = 7  # 30-240 min, pauză 15 min, certificare nivel 2, flux COORDINATOR_AND_ADMIN
HPC_ID = 10  # 60-720 min, fără pauză și fără certificare, flux AUTO
RAMAN_ID = 12  # 30-120 min, pauză 10 min, check-in 15 min, certificare nivel 1, flux COORDINATOR
PROJECT_ZNO = 2  # echipa 1
PROJECT_MD = 3  # echipa 2
UNKNOWN_ID = 999_999

# Datele cererilor sunt în aprilie 2027: în viitor și înainte să expire certificările Anei.
DAY = "2027-04-14"

INSERT_RESERVATION = text(
    """
    INSERT INTO reservations (resource_id, requester_id, project_id, start_at, end_at, purpose,
                              status, approval_flow, check_in_deadline, cancelled_at)
    VALUES (:resource_id, :requester_id, :project_id, :start, :end, 'Rezervare existentă',
            :status, 'COORDINATOR', CAST(:start AS timestamptz) + interval '5 minutes',
            CASE WHEN :status = 'CANCELLED' THEN now() END)
    """
)


def at(time: str, day: str = DAY) -> str:
    return f"{day}T{time}:00+03:00"


def body(**overrides: Any) -> dict[str, Any]:
    request = {
        "resourceId": RAMAN_ID,
        "projectId": PROJECT_ZNO,
        "start": at("14:00"),
        "end": at("15:00"),
        "purpose": "Spectre Raman pentru filmele de ZnO.",
    }
    return request | overrides


def add_reservation(
    db_session: Session, start: str, end: str, status: str = "PENDING", resource_id: int = RAMAN_ID
) -> None:
    db_session.execute(
        INSERT_RESERVATION,
        {
            "resource_id": resource_id,
            "requester_id": STUDENT_IOANA,
            "project_id": PROJECT_ZNO,
            "start": start,
            "end": end,
            "status": status,
        },
    )


def create(client: TestClient, **overrides: Any) -> Any:
    return client.post("/api/reservations", json=body(**overrides))


def assert_problem(response: Any, status: int, code: str, detail: str | None = None) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    problem = response.json()
    assert problem["code"] == code
    if detail is not None:
        assert problem["detail"] == detail


def reservations_on(db_session: Session, resource_id: int) -> int:
    query = text(
        """
        SELECT count(*) FROM reservations
        WHERE resource_id = :id AND start_at >= CAST(:day AS date)
          AND start_at < CAST(:day AS date) + 1
          AND status IN ('PENDING', 'PENDING_ADMIN', 'CONFIRMED', 'IN_PROGRESS')
        """
    )
    return int(db_session.scalar(query, {"id": resource_id, "day": DAY}) or 0)


# --- Cererea reușită ---------------------------------------------------------------------


def test_student_request_is_pending_with_location_and_check_in_deadline(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)
    response = create(client, purpose="  Spectre Raman pentru filmele de ZnO.  ")
    assert response.status_code == 201, response.text
    reservation = response.json()
    assert reservation["status"] == "PENDING"
    assert reservation["approvalFlow"] == "COORDINATOR"
    assert reservation["resource"]["id"] == RAMAN_ID
    assert reservation["project"]["id"] == PROJECT_ZNO
    assert reservation["requester"]["id"] == STUDENT_ANA
    assert reservation["purpose"] == "Spectre Raman pentru filmele de ZnO."
    assert reservation["hours"] == 1
    assert reservation["approvals"] == []
    assert datetime.fromisoformat(reservation["checkInDeadline"]) == datetime.fromisoformat(
        at("14:15")
    )
    assert response.headers["location"].endswith(f"/api/reservations/{reservation['id']}")
    assert client.get(response.headers["location"]).status_code == 200
    assert reservations_on(db_session, RAMAN_ID) == 1


def test_auto_flow_resource_is_confirmed_directly(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)
    response = create(client, resourceId=HPC_ID, start=at("09:00"), end=at("12:00"))
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "CONFIRMED"
    assert response.json()["approvalFlow"] == "AUTO"


def test_team_coordinator_reservation_is_confirmed_directly(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(COORDINATOR_ANDREI)
    response = create(client, resourceId=SEM_ID)
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "CONFIRMED"


def test_gap_equal_to_the_break_is_allowed(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    add_reservation(db_session, at("13:00"), at("13:50"))
    as_user(STUDENT_ANA)
    response = create(client)
    assert response.status_code == 201, response.text


def test_gap_equal_to_the_break_before_the_next_reservation_is_allowed(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    add_reservation(db_session, at("15:10"), at("16:00"))
    as_user(STUDENT_ANA)
    assert create(client).status_code == 201


@pytest.mark.parametrize(("start", "end"), [("14:00", "14:30"), ("14:00", "16:00")])
def test_duration_equal_to_the_limits_is_allowed(
    client: TestClient, as_user: Callable[[int], None], start: str, end: str
) -> None:
    as_user(STUDENT_ANA)
    assert create(client, start=at(start), end=at(end)).status_code == 201


def test_researcher_can_request(client: TestClient, as_user: Callable[[int], None]) -> None:
    as_user(COORDINATOR_RADU)
    response = create(client, resourceId=HPC_ID, projectId=PROJECT_MD)
    assert response.status_code == 201, response.text


def test_cancelled_reservation_does_not_block_the_interval(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    add_reservation(db_session, at("14:00"), at("15:00"), status="CANCELLED")
    as_user(STUDENT_ANA)
    assert create(client).status_code == 201


# --- Drepturi și existență ---------------------------------------------------------------


def test_resource_admin_cannot_request(client: TestClient) -> None:
    assert_problem(create(client), 403, "ACCESS_DENIED")


@pytest.mark.parametrize(
    ("overrides", "detail"),
    [
        ({"resourceId": UNKNOWN_ID}, f"Resursa {UNKNOWN_ID} nu există."),
        ({"projectId": UNKNOWN_ID}, f"Proiectul {UNKNOWN_ID} nu există."),
    ],
)
def test_unknown_resource_or_project_is_not_found(
    client: TestClient, as_user: Callable[[int], None], overrides: dict[str, Any], detail: str
) -> None:
    as_user(STUDENT_ANA)
    assert_problem(create(client, **overrides), 404, "NOT_FOUND", detail)


def test_deleted_resource_is_not_found(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    db_session.execute(
        text("UPDATE resources SET deleted_at = now() WHERE id = :id"), {"id": RAMAN_ID}
    )
    as_user(STUDENT_ANA)
    assert_problem(create(client), 404, "NOT_FOUND")


# --- Validarea corpului ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"end": at("14:00")}, "end"),
        ({"end": at("13:00")}, "end"),
        ({"purpose": "  ab "}, "purpose"),
        ({"start": "2027-04-14T14:00:00"}, "start"),
        ({"resourceId": 0}, "resourceId"),
        ({"projectId": 0}, "projectId"),
        ({"purpose": "x" * 501}, "purpose"),
    ],
)
def test_invalid_body_is_rejected(
    client: TestClient, as_user: Callable[[int], None], overrides: dict[str, Any], field: str
) -> None:
    as_user(STUDENT_ANA)
    response = create(client, **overrides)
    assert_problem(response, 400, "VALIDATION_FAILED")
    assert field in [error["field"] for error in response.json()["errors"]]


# --- Regulile resursei -------------------------------------------------------------------


def test_inactive_resource_is_rejected(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    db_session.execute(
        text("UPDATE resources SET status = 'FAULTY' WHERE id = :id"), {"id": RAMAN_ID}
    )
    as_user(STUDENT_ANA)
    assert_problem(create(client), 422, "RESOURCE_NOT_ACTIVE")


def test_interval_in_the_past_is_rejected(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)
    response = create(client, start=at("14:00", "2026-01-14"), end=at("15:00", "2026-01-14"))
    assert_problem(response, 422, "INTERVAL_IN_PAST")


@pytest.mark.parametrize(("start", "end"), [("14:00", "14:20"), ("14:00", "16:30")])
def test_duration_outside_the_rules_is_rejected(
    client: TestClient, as_user: Callable[[int], None], start: str, end: str
) -> None:
    as_user(STUDENT_ANA)
    response = create(client, start=at(start), end=at(end))
    assert_problem(
        response, 422, "DURATION_OUT_OF_RANGE", "Durata trebuie să fie între 30 min și 2 h."
    )


# --- Suprapuneri și pauză ----------------------------------------------------------------


@pytest.mark.parametrize("status", ["PENDING", "PENDING_ADMIN", "CONFIRMED", "IN_PROGRESS"])
def test_overlapping_active_reservation_is_a_conflict(
    client: TestClient, db_session: Session, as_user: Callable[[int], None], status: str
) -> None:
    add_reservation(db_session, at("14:30"), at("15:30"), status=status)
    as_user(STUDENT_ANA)
    response = create(client)
    assert_problem(
        response, 409, "SLOT_UNAVAILABLE", "Intervalul 14.04.2027, 14:00-15:00 nu mai este liber."
    )
    assert response.json()["alternativeSlots"] == []


def test_overlapping_maintenance_is_a_conflict(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    db_session.execute(
        text(
            """
            INSERT INTO maintenance_blocks (resource_id, work_type, start_at, end_at, reason,
                                            created_by)
            VALUES (:id, 'CALIBRATION', :start, NULL, 'Calibrare', 4)
            """
        ),
        {"id": RAMAN_ID, "start": at("14:45")},
    )
    as_user(STUDENT_ANA)
    assert_problem(create(client), 409, "SLOT_UNAVAILABLE")


@pytest.mark.parametrize(
    ("status", "ended_at", "cancelled_at"),
    [("ENDED", "13:30", None), ("CANCELLED", None, "13:00")],
)
def test_ended_or_cancelled_maintenance_does_not_block(
    client: TestClient,
    db_session: Session,
    as_user: Callable[[int], None],
    status: str,
    ended_at: str | None,
    cancelled_at: str | None,
) -> None:
    db_session.execute(
        text(
            """
            INSERT INTO maintenance_blocks (resource_id, work_type, start_at, end_at, reason,
                                            status, created_by, ended_at, cancelled_at)
            VALUES (:id, 'MAINTENANCE', :start, :end, 'Curățare', :status, 4, :ended, :cancelled)
            """
        ),
        {
            "id": RAMAN_ID,
            "start": at("13:00"),
            "end": at("18:00"),
            "status": status,
            "ended": at(ended_at) if ended_at else None,
            "cancelled": at(cancelled_at) if cancelled_at else None,
        },
    )
    as_user(STUDENT_ANA)
    assert create(client).status_code == 201


def test_maintenance_needs_no_break(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    db_session.execute(
        text(
            """
            INSERT INTO maintenance_blocks (resource_id, work_type, start_at, end_at, reason,
                                            created_by)
            VALUES (:id, 'MAINTENANCE', :start, :end, 'Curățare', 4)
            """
        ),
        {"id": RAMAN_ID, "start": at("15:00"), "end": at("16:00")},
    )
    as_user(STUDENT_ANA)
    assert create(client).status_code == 201


def test_break_shorter_than_the_rule_is_rejected(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    add_reservation(db_session, at("15:05"), at("16:00"))
    as_user(STUDENT_ANA)
    assert_problem(
        create(client),
        422,
        "BREAK_NOT_RESPECTED",
        "Între rezervări trebuie o pauză de cel puțin 10 min.",
    )


def test_overlap_is_reported_before_the_break(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    add_reservation(db_session, at("13:00"), at("13:55"))
    add_reservation(db_session, at("14:30"), at("15:30"))
    as_user(STUDENT_ANA)
    assert_problem(create(client), 409, "SLOT_UNAVAILABLE")


def test_simultaneous_request_is_a_conflict(
    client: TestClient,
    db_session: Session,
    as_user: Callable[[int], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A doua cerere trece de verificare înainte ca prima să fie salvată: o oprește baza."""
    add_reservation(db_session, at("14:00"), at("15:00"))
    db_session.commit()
    monkeypatch.setattr(ReservationRepository, "overlaps_reservation", lambda *_, **__: False)
    as_user(STUDENT_ANA)
    response = create(client)
    assert_problem(response, 409, "SLOT_UNAVAILABLE")
    assert response.json()["alternativeSlots"] == []
    assert reservations_on(db_session, RAMAN_ID) == 1


# --- Certificare, echipă, buget ----------------------------------------------------------


def test_missing_certification_is_rejected(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_IOANA)
    assert_problem(
        create(client),
        422,
        "CERTIFICATION_MISSING",
        "Resursa cere certificarea de nivel 1, iar tu nu ai o certificare validă.",
    )


def test_lower_certification_level_is_rejected(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_IOANA)
    assert_problem(
        create(client, resourceId=SEM_ID),
        422,
        "CERTIFICATION_MISSING",
        "Resursa cere certificarea de nivel 2, iar tu ai nivelul 1.",
    )


def test_certification_expiring_before_the_interval_is_rejected(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)
    response = create(client, start=at("10:00", "2027-11-02"), end=at("11:00", "2027-11-02"))
    assert_problem(response, 422, "CERTIFICATION_MISSING")


def test_revoked_certification_is_rejected(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    db_session.execute(
        text(
            """
            UPDATE certifications SET revoked_at = now(), revoked_by = 4, revoke_reason = 'Test'
            WHERE user_id = :user AND resource_id = :resource
            """
        ),
        {"user": STUDENT_ANA, "resource": RAMAN_ID},
    )
    as_user(STUDENT_ANA)
    assert_problem(create(client), 422, "CERTIFICATION_MISSING")


def test_project_of_another_team_is_rejected(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)
    assert_problem(
        create(client, projectId=PROJECT_MD),
        422,
        "NOT_PROJECT_MEMBER",
        "Nu faci parte din echipa acestui proiect.",
    )


def test_request_over_the_remaining_budget_is_rejected(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    db_session.execute(
        text(
            """
            UPDATE projects
            SET budget_hours = budget_hours
                - (SELECT remaining_hours FROM project_budgets WHERE id = :id) + 1
            WHERE id = :id
            """
        ),
        {"id": PROJECT_ZNO},
    )
    as_user(STUDENT_ANA)
    assert_problem(
        create(client, end=at("15:30")),
        422,
        "BUDGET_EXCEEDED",
        "Proiectul mai are 1 h din buget, iar cererea are 1.5 h.",
    )
    assert create(client).status_code == 201
