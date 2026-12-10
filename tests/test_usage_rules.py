from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

# Datele de test (db/seed.sql).
ADMIN_MIHAI = 4  # utilizatorul implicit; administrează SEM, TEM și Raman
SYSTEM_ADMIN_ELENA = 1
STUDENT_ANA = 3  # echipa 1; certificată pe Raman (nivel 1)
RAMAN_ID = 12  # 30-120 min, pauză 10 min, check-in 15 min, nivel 1, flux COORDINATOR
HPC_ID = 10  # administrată de Vlad
PROJECT_ZNO = 2
UNKNOWN_ID = 999_999

RULES_URL = f"/api/resources/{RAMAN_ID}/usage-rules"


def rules(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "minDurationMinutes": 30,
        "maxDurationMinutes": 60,
        "breakBetweenMinutes": 15,
        "checkInDeadlineMinutes": 20,
        "requiredCertificationLevel": 1,
        "approvalFlow": "COORDINATOR",
    }
    return body | overrides


def request_raman(client: TestClient, start: str, end: str) -> Any:
    return client.post(
        "/api/reservations",
        json={
            "resourceId": RAMAN_ID,
            "projectId": PROJECT_ZNO,
            "start": f"2027-04-14T{start}:00+03:00",
            "end": f"2027-04-14T{end}:00+03:00",
            "purpose": "Spectre Raman pentru filmele de ZnO.",
        },
    )


def test_get_usage_rules_returns_rules_and_approval_flow(client: TestClient) -> None:
    response = client.get(RULES_URL)

    assert response.status_code == 200
    assert response.json() | {"updatedAt": None, "updatedBy": None} == {
        "minDurationMinutes": 30,
        "maxDurationMinutes": 120,
        "breakBetweenMinutes": 10,
        "checkInDeadlineMinutes": 15,
        "requiredCertificationLevel": 1,
        "approvalFlow": "COORDINATOR",
        "updatedAt": None,
        "updatedBy": None,
    }


def test_any_authenticated_user_can_read_rules(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)

    assert client.get(RULES_URL).status_code == 200


def test_update_usage_rules_saves_them_with_author(client: TestClient) -> None:
    response = client.put(RULES_URL, json=rules(approvalFlow="COORDINATOR_AND_ADMIN"))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["maxDurationMinutes"] == 60
    assert body["breakBetweenMinutes"] == 15
    assert body["checkInDeadlineMinutes"] == 20
    assert body["approvalFlow"] == "COORDINATOR_AND_ADMIN"
    assert body["updatedBy"]["id"] == ADMIN_MIHAI
    assert client.get(RULES_URL).json() == body
    detail = client.get(f"/api/resources/{RAMAN_ID}").json()
    assert detail["approvalFlow"] == "COORDINATOR_AND_ADMIN"
    assert detail["usageRule"] == body


@pytest.mark.parametrize("level", [None, 0])
def test_level_null_or_zero_means_no_certification(client: TestClient, level: int | None) -> None:
    response = client.put(RULES_URL, json=rules(requiredCertificationLevel=level))

    assert response.status_code == 200, response.text
    assert response.json()["requiredCertificationLevel"] is None
    assert client.get(f"/api/resources/{RAMAN_ID}").json()["requiredCertificationLevel"] is None


def test_min_duration_equal_to_max_is_allowed(client: TestClient) -> None:
    response = client.put(RULES_URL, json=rules(minDurationMinutes=60, maxDurationMinutes=60))

    assert response.status_code == 200, response.text


def test_min_duration_greater_than_max_returns_400(client: TestClient) -> None:
    response = client.put(RULES_URL, json=rules(minDurationMinutes=90, maxDurationMinutes=60))

    assert response.status_code == 400
    assert response.json()["code"] == "VALIDATION_FAILED"
    assert response.json()["errors"] == [
        {
            "field": "minDurationMinutes",
            "message": "Durata minimă nu poate fi mai mare decât durata maximă.",
        }
    ]
    assert client.get(RULES_URL).json()["maxDurationMinutes"] == 120


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("checkInDeadlineMinutes", 14),
        ("checkInDeadlineMinutes", 31),
        ("minDurationMinutes", -1),
        ("maxDurationMinutes", 0),
        ("breakBetweenMinutes", -5),
        ("requiredCertificationLevel", 6),
        ("approvalFlow", "MANUAL"),
        ("maxDurationMinutes", "două ore"),
    ],
)
def test_invalid_rule_values_return_400(client: TestClient, field: str, value: Any) -> None:
    response = client.put(RULES_URL, json=rules(**{field: value}))

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == field


def test_missing_fields_return_400(client: TestClient) -> None:
    response = client.put(RULES_URL, json={"approvalFlow": "AUTO"})

    assert response.status_code == 400
    assert {error["field"] for error in response.json()["errors"]} == {
        "minDurationMinutes",
        "maxDurationMinutes",
        "breakBetweenMinutes",
        "checkInDeadlineMinutes",
    }


def test_administrator_of_another_resource_cannot_update_rules(client: TestClient) -> None:
    response = client.put(f"/api/resources/{HPC_ID}/usage-rules", json=rules())

    assert response.status_code == 403
    assert response.json()["code"] == "ACCESS_DENIED"


def test_student_cannot_update_rules(client: TestClient, as_user: Callable[[int], None]) -> None:
    as_user(STUDENT_ANA)

    assert client.put(RULES_URL, json=rules()).status_code == 403


def test_system_admin_can_update_any_resource_rules(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(SYSTEM_ADMIN_ELENA)

    response = client.put(f"/api/resources/{HPC_ID}/usage-rules", json=rules())

    assert response.status_code == 200, response.text
    assert response.json()["updatedBy"]["id"] == SYSTEM_ADMIN_ELENA


@pytest.mark.parametrize("method", ["get", "put"])
def test_unknown_resource_returns_404(client: TestClient, method: str) -> None:
    response = client.request(method, f"/api/resources/{UNKNOWN_ID}/usage-rules", json=rules())

    assert response.status_code == 404


def test_rules_require_authentication(real_auth: TestClient) -> None:
    assert real_auth.get(RULES_URL).status_code == 401
    assert real_auth.put(RULES_URL, json=rules()).status_code == 401


def test_new_request_respects_the_new_maximum_duration(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    # Înainte de modificare, 90 de minute sunt permise (maximul era 2 h).
    as_user(STUDENT_ANA)
    assert request_raman(client, "09:00", "10:30").status_code == 201
    as_user(ADMIN_MIHAI)
    assert client.put(RULES_URL, json=rules(maxDurationMinutes=60)).status_code == 200

    as_user(STUDENT_ANA)
    response = request_raman(client, "14:00", "15:30")

    assert response.status_code == 422
    assert response.json()["code"] == "DURATION_OUT_OF_RANGE"
    assert response.json()["detail"] == "Durata trebuie să fie între 30 min și 1 h."


def test_existing_requests_are_not_changed_by_new_rules(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)
    created = request_raman(client, "09:00", "10:30").json()
    as_user(ADMIN_MIHAI)

    client.put(RULES_URL, json=rules(maxDurationMinutes=60, approvalFlow="AUTO"))

    reservation = client.get(f"/api/reservations/{created['id']}").json()
    assert reservation["status"] == "PENDING"
    assert reservation["approvalFlow"] == "COORDINATOR"


def test_new_request_follows_the_new_approval_flow(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    client.put(RULES_URL, json=rules(approvalFlow="AUTO"))
    as_user(STUDENT_ANA)

    response = request_raman(client, "14:00", "15:00")

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "CONFIRMED"


def test_new_request_respects_the_new_break(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    client.put(RULES_URL, json=rules(breakBetweenMinutes=30))
    as_user(STUDENT_ANA)
    assert request_raman(client, "09:00", "10:00").status_code == 201

    response = request_raman(client, "10:15", "11:00")

    assert response.status_code == 422
    assert response.json()["code"] == "BREAK_NOT_RESPECTED"


def test_new_request_respects_the_new_certification_level(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    # Ana are certificare de nivel 1 pe Raman.
    client.put(RULES_URL, json=rules(requiredCertificationLevel=2))
    as_user(STUDENT_ANA)

    response = request_raman(client, "14:00", "15:00")

    assert response.status_code == 422
    assert response.json()["code"] == "CERTIFICATION_MISSING"
