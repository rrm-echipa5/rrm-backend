from collections.abc import Callable

from fastapi.testclient import TestClient

NOV_FROM = "2026-11-01T00:00:00+02:00"
NOV_TO = "2026-12-01T00:00:00+02:00"
EMPTY_FROM = "2025-01-01T00:00:00+02:00"
EMPTY_TO = "2025-02-01T00:00:00+02:00"


def test_resource_usage_november_seed_matches_expected_figures(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(1)  # Elena Marin, SYSTEM_ADMIN
    response = client.get(
        "/api/reports/resource-usage",
        params={"from": NOV_FROM, "to": NOV_TO},
    )
    assert response.status_code == 200
    body = response.json()

    by_id = {item["resourceId"]: item for item in body["resources"]}
    assert set(by_id.keys()) == {7, 9, 10, 11, 12}

    # SEM (7): 1046 CONFIRMED (2h); mentenante 30 (9h) + 31 (34h) = 43h scazute din 720h.
    sem = by_id[7]
    assert sem["bookedHours"] == 2.0
    assert sem["maintenanceHours"] == 43.0
    assert sem["availableHours"] == 677.0
    assert sem["confirmedCount"] == 1
    assert sem["noShowCount"] == 0
    assert sem["noShowRate"] == 0.0

    # Cluster HPC (10): 1043 CONFIRMED (12h), fara mentenanta.
    assert by_id[10]["bookedHours"] == 12.0
    assert by_id[10]["availableHours"] == 720.0

    # Sala C105 (11): 1047 AUTO_CANCELLED -> no-show 1/1 = 1.0, bookedHours 0.
    assert by_id[11]["bookedHours"] == 0.0
    assert by_id[11]["confirmedCount"] == 1
    assert by_id[11]["noShowCount"] == 1
    assert by_id[11]["noShowRate"] == 1.0

    # Spectrometru Raman (12): 1041 COMPLETED (2h).
    assert by_id[12]["bookedHours"] == 2.0
    assert body["totalBookedHours"] == 16.0
    assert body["totalNoShowCount"] == 1
    assert len(body["weeklySeries"]) >= 2


def test_resource_usage_empty_period_returns_zero_metrics(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(1)
    response = client.get(
        "/api/reports/resource-usage",
        params={"from": EMPTY_FROM, "to": EMPTY_TO},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["totalBookedHours"] == 0.0
    assert body["averageUtilizationRate"] == 0.0
    assert body["overallNoShowRate"] == 0.0
    assert body["weeklySeries"] == []


def test_resource_usage_role_scoping(client: TestClient, as_user: Callable[[int], None]) -> None:
    # Mihai Ionescu (4, RESOURCE_ADMIN): doar resursele 7, 9, 12.
    as_user(4)
    own = client.get("/api/reports/resource-usage", params={"from": NOV_FROM, "to": NOV_TO})
    assert own.status_code == 200
    assert {item["resourceId"] for item in own.json()["resources"]} == {7, 9, 12}

    forbidden_res = client.get(
        "/api/reports/resource-usage",
        params={"from": NOV_FROM, "to": NOV_TO, "resourceId": 10},
    )
    assert forbidden_res.status_code == 403

    # Studentul (3) nu are acces la rapoarte.
    as_user(3)
    student_res = client.get(
        "/api/reports/resource-usage", params={"from": NOV_FROM, "to": NOV_TO}
    )
    assert student_res.status_code == 403


def test_project_hours_november_seed_and_role_scoping(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(1)
    response = client.get("/api/reports/project-hours", params={"from": NOV_FROM, "to": NOV_TO})
    assert response.status_code == 200
    body = response.json()
    projects = {proj["projectId"]: proj for team in body["teams"] for proj in team["projects"]}
    # Proiectul 1: 1041 (2h) + 1046 (2h) = 4h consumate (exact exemplul din KAN-221).
    assert projects[1]["periodHours"] == 4.0
    assert projects[1]["usedHours"] == 4.0
    assert projects[1]["remainingHours"] == 116.0
    assert projects[2]["periodHours"] == 0.0
    assert projects[3]["periodHours"] == 12.0

    # Coordonatorul echipei 1 (Andrei Rusu, id 2) vede doar echipa 1.
    as_user(2)
    coord = client.get("/api/reports/project-hours", params={"from": NOV_FROM, "to": NOV_TO})
    assert coord.status_code == 200
    assert [team["teamId"] for team in coord.json()["teams"]] == [1]

    other_team = client.get(
        "/api/reports/project-hours",
        params={"from": NOV_FROM, "to": NOV_TO, "teamId": 2},
    )
    assert other_team.status_code == 403

    # RESOURCE_ADMIN (4) și STUDENT (3) primesc 403 pe project-hours.
    as_user(4)
    assert (
        client.get(
            "/api/reports/project-hours", params={"from": NOV_FROM, "to": NOV_TO}
        ).status_code
        == 403
    )
    as_user(3)
    assert (
        client.get(
            "/api/reports/project-hours", params={"from": NOV_FROM, "to": NOV_TO}
        ).status_code
        == 403
    )


def test_reports_period_validation(client: TestClient, as_user: Callable[[int], None]) -> None:
    as_user(1)
    inverted = client.get("/api/reports/resource-usage", params={"from": NOV_TO, "to": NOV_FROM})
    assert inverted.status_code == 400

    too_long = client.get(
        "/api/reports/project-hours",
        params={"from": "2025-01-01T00:00:00+02:00", "to": "2026-06-01T00:00:00+02:00"},
    )
    assert too_long.status_code == 400
