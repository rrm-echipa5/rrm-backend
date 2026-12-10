from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

# Utilizatorii din datele de test (db/seed.sql).
SYSTEM_ADMIN_ELENA = 1
COORDINATOR_ANDREI = 2  # coordonează echipa 1 (proiectele 1 și 2)
STUDENT_ANA = 3
ADMIN_MIHAI = 4  # administrează SEM, TEM și Raman
STUDENT_IOANA = 5
COORDINATOR_RADU = 6  # coordonează echipa 2
ADMIN_VLAD = 7  # administrează resursele AUTO
SEM_ID = 7
RAMAN_ID = 12
PROJECT_NANO = 1
PENDING_ADMIN_1042 = 1042  # Ana, SEM, avizul lui Mihai
PENDING_1048 = 1048  # Ioana, Raman, decizia lui Andrei
COMPLETED_1041 = 1041  # Ana, Raman
UNKNOWN_ID = 999_999

URL = "/api/approval-requests"

# Cereri noi, în viitor, pe zile diferite, ca să nu se suprapună.
INSERT_PENDING = text(
    """
    INSERT INTO reservations (resource_id, requester_id, project_id, start_at, end_at, purpose,
                              status, approval_flow, check_in_deadline)
    VALUES (:resource_id, :requester_id, :project_id,
            '2027-03-01 10:00+02'::timestamptz + make_interval(days => :day),
            '2027-03-01 11:00+02'::timestamptz + make_interval(days => :day),
            'Test de aprobare', :status, :approval_flow,
            '2027-03-01 10:15+02'::timestamptz + make_interval(days => :day))
    RETURNING id
    """
)


def add_pending(  # noqa: PLR0913 - câmpurile cererii de test
    db_session: Session,
    *,
    day: int,
    status: str = "PENDING",
    resource_id: int = RAMAN_ID,
    requester_id: int = STUDENT_ANA,
    project_id: int = PROJECT_NANO,
    approval_flow: str = "COORDINATOR",
) -> int:
    reservation_id = db_session.scalar(
        INSERT_PENDING,
        {
            "resource_id": resource_id,
            "requester_id": requester_id,
            "project_id": project_id,
            "status": status,
            "approval_flow": approval_flow,
            "day": day,
        },
    )
    assert reservation_id is not None
    return int(reservation_id)


def ids(body: dict[str, Any]) -> list[int]:
    return [item["reservationId"] for item in body["content"]]


def test_coordinator_sees_pending_request_1048(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(COORDINATOR_ANDREI)

    response = client.get(URL)

    assert response.status_code == 200
    body = response.json()
    assert ids(body) == [PENDING_1048]
    assert body["page"] == {"page": 0, "size": 20, "totalElements": 1, "totalPages": 1}
    request = body["content"][0]
    assert request["status"] == "PENDING"
    assert request["stage"] == "COORDINATOR"
    assert request["approvalFlow"] == "COORDINATOR"
    assert request["requester"]["name"] == "Ioana Dumitru"
    assert request["resource"] == {"id": RAMAN_ID, "name": "Spectrometru Raman"}
    assert request["hours"] == 1.5
    assert request["previousApprovals"] == []
    assert request["project"]["remainingHours"] == 60
    assert request["checks"] == {
        "resourceActive": True,
        "certificationValid": False,
        "requiredCertificationLevel": 1,
        "requesterCertificationLevel": None,
        "projectMember": True,
        "budgetSufficient": True,
        "remainingHours": 60,
        "canApprove": False,
        "blockingCodes": ["CERTIFICATION_MISSING"],
    }


def test_resource_admin_sees_1042_with_all_checks_passed(client: TestClient) -> None:
    response = client.get(URL)

    assert response.status_code == 200
    body = response.json()
    assert ids(body) == [PENDING_ADMIN_1042]
    request = body["content"][0]
    assert request["status"] == "PENDING_ADMIN"
    assert request["stage"] == "RESOURCE_ADMIN"
    assert request["project"] == {
        "id": PROJECT_NANO,
        "title": "Nanostructuri pentru senzori de gaz",
        "team": {
            "id": 1,
            "name": "Laboratorul de Nanomateriale",
            "coordinator": {
                "id": COORDINATOR_ANDREI,
                "name": "Andrei Rusu",
                "email": "andrei.rusu@usv.ro",
            },
        },
        "budgetHours": 120,
        "usedHours": 4,
        "remainingHours": 116,
    }
    assert [
        (approval["stage"], approval["decision"], approval["approver"]["id"])
        for approval in request["previousApprovals"]
    ] == [("COORDINATOR", "APPROVED", COORDINATOR_ANDREI)]
    assert request["checks"] == {
        "resourceActive": True,
        "certificationValid": True,
        "requiredCertificationLevel": 2,
        "requesterCertificationLevel": 2,
        "projectMember": True,
        "budgetSufficient": True,
        "remainingHours": 116,
        "canApprove": True,
        "blockingCodes": [],
    }


def test_details_match_the_list(client: TestClient, as_user: Callable[[int], None]) -> None:
    listed = client.get(URL).json()["content"][0]

    response = client.get(f"{URL}/{PENDING_ADMIN_1042}")

    assert response.status_code == 200
    assert response.json() == listed
    as_user(COORDINATOR_ANDREI)
    assert client.get(f"{URL}/{PENDING_1048}").json()["reservationId"] == PENDING_1048


@pytest.mark.parametrize("user_id", [STUDENT_ANA, SYSTEM_ADMIN_ELENA])
def test_list_is_forbidden_for_non_approver_roles(
    client: TestClient, as_user: Callable[[int], None], user_id: int
) -> None:
    as_user(user_id)

    response = client.get(URL)

    assert response.status_code == 403
    assert response.json()["code"] == "ACCESS_DENIED"


@pytest.mark.parametrize(
    ("user_id", "reservation_id"),
    [
        (COORDINATOR_ANDREI, PENDING_ADMIN_1042),
        (ADMIN_MIHAI, PENDING_1048),
        (COORDINATOR_RADU, PENDING_1048),
        (ADMIN_VLAD, PENDING_ADMIN_1042),
        (STUDENT_ANA, PENDING_ADMIN_1042),
        (COORDINATOR_RADU, COMPLETED_1041),
    ],
)
def test_details_are_forbidden_for_others_than_the_stage_approver(
    client: TestClient, as_user: Callable[[int], None], user_id: int, reservation_id: int
) -> None:
    as_user(user_id)

    response = client.get(f"{URL}/{reservation_id}")

    assert response.status_code == 403
    assert response.json()["code"] == "ACCESS_DENIED"


def test_details_of_a_decided_request_are_a_conflict(client: TestClient) -> None:
    response = client.get(f"{URL}/{COMPLETED_1041}")

    assert response.status_code == 409
    assert response.json()["code"] == "INVALID_STATE"


def test_unknown_request_is_not_found(client: TestClient) -> None:
    assert client.get(f"{URL}/{UNKNOWN_ID}").status_code == 404


def test_other_coordinator_has_no_requests(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(COORDINATOR_RADU)

    body = client.get(URL).json()

    assert body["content"] == []
    assert body["page"]["totalElements"] == 0


def test_stage_and_resource_filters(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    sem_request = add_pending(
        db_session,
        day=0,
        resource_id=SEM_ID,
        approval_flow="COORDINATOR_AND_ADMIN",
    )
    as_user(COORDINATOR_ANDREI)

    assert set(ids(client.get(URL).json())) == {PENDING_1048, sem_request}
    assert ids(client.get(URL, params={"resourceId": SEM_ID}).json()) == [sem_request]
    assert ids(client.get(URL, params={"stage": "COORDINATOR"}).json()) == [
        PENDING_1048,
        sem_request,
    ]
    assert ids(client.get(URL, params={"stage": "RESOURCE_ADMIN"}).json()) == []
    as_user(ADMIN_MIHAI)
    assert ids(client.get(URL, params={"stage": "COORDINATOR"}).json()) == []


def test_sorting_and_paging(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    later = add_pending(db_session, day=5)
    sooner = add_pending(db_session, day=2)
    as_user(COORDINATOR_ANDREI)

    assert ids(client.get(URL).json()) == [PENDING_1048, sooner, later]
    assert ids(client.get(URL, params={"sort": "start,desc"}).json()) == [
        later,
        sooner,
        PENDING_1048,
    ]
    second = client.get(URL, params={"page": 1, "size": 2}).json()
    assert ids(second) == [later]
    assert second["page"] == {"page": 1, "size": 2, "totalElements": 3, "totalPages": 2}
    assert client.get(URL, params={"sort": "purpose"}).status_code == 400


@pytest.mark.parametrize(
    ("statement", "field", "code"),
    [
        (
            "UPDATE resources SET status = 'MAINTENANCE' WHERE id = 7",
            "resourceActive",
            "RESOURCE_NOT_ACTIVE",
        ),
        (
            "UPDATE certifications SET revoked_at = now(), revoked_by = 4,"
            " revoke_reason = 'Test' WHERE user_id = 3 AND resource_id = 7",
            "certificationValid",
            "CERTIFICATION_MISSING",
        ),
        (
            "UPDATE certifications SET expires_at = current_date - 1"
            " WHERE user_id = 3 AND resource_id = 7",
            "certificationValid",
            "CERTIFICATION_MISSING",
        ),
        (
            "UPDATE certifications SET level = 1 WHERE user_id = 3 AND resource_id = 7",
            "certificationValid",
            "CERTIFICATION_MISSING",
        ),
        (
            "DELETE FROM team_members WHERE team_id = 1 AND user_id = 3",
            "projectMember",
            "NOT_PROJECT_MEMBER",
        ),
        (
            "UPDATE projects SET budget_hours = 5 WHERE id = 1",
            "budgetSufficient",
            "BUDGET_EXCEEDED",
        ),
    ],
)
def test_each_failed_check_blocks_the_approval(
    client: TestClient, db_session: Session, statement: str, field: str, code: str
) -> None:
    db_session.execute(text(statement))

    checks = client.get(f"{URL}/{PENDING_ADMIN_1042}").json()["checks"]

    assert checks[field] is False
    assert checks["canApprove"] is False
    assert checks["blockingCodes"] == [code]


def test_certification_must_be_valid_until_the_end_of_the_reservation(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    db_session.execute(
        text(
            "UPDATE certifications SET expires_at = '2027-03-01'"
            " WHERE user_id = 3 AND resource_id = 12"
        )
    )
    on_expiry_day = add_pending(db_session, day=0)
    after_expiry = add_pending(db_session, day=1)
    as_user(COORDINATOR_ANDREI)

    valid = client.get(f"{URL}/{on_expiry_day}").json()["checks"]
    expired = client.get(f"{URL}/{after_expiry}").json()["checks"]

    assert valid["certificationValid"] is True
    assert expired["certificationValid"] is False
    assert expired["requesterCertificationLevel"] is None
    assert expired["blockingCodes"] == ["CERTIFICATION_MISSING"]


def test_budget_check_reports_remaining_hours_before_the_request(
    client: TestClient, db_session: Session
) -> None:
    db_session.execute(text("UPDATE projects SET budget_hours = 6 WHERE id = 1"))

    checks = client.get(f"{URL}/{PENDING_ADMIN_1042}").json()["checks"]

    assert checks["remainingHours"] == 2
    assert checks["budgetSufficient"] is True
