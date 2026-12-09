"""Teste pentru proiecte și bugetul de ore: `/teams/{id}/projects`, `/projects/{id}` (KAN-110)."""

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.modules.projects.models import Project

ELENA, ANDREI, ANA, MIHAI, IOANA, RADU = 1, 2, 3, 4, 5, 6
NANO, CALCUL = 1, 2
SENZORI, ZNO, SIMULARI = 1, 2, 3  # 4 ore consumate din 120; 0 din 60; 12 din 200


@pytest.fixture
def act_as(client: TestClient, as_user: Callable[[int], None]) -> Callable[[int], TestClient]:
    """Clientul în numele utilizatorului dat."""

    def switch(user_id: int) -> TestClient:
        as_user(user_id)
        return client

    return switch


def hours(body: dict[str, Any]) -> tuple[float, float, float]:
    return body["budgetHours"], body["usedHours"], body["remainingHours"]


# GET /teams/{teamId}/projects -----------------------------------------------------------------


@pytest.mark.parametrize("user_id", [ELENA, ANDREI, ANA, IOANA])
def test_members_and_admin_list_team_projects(
    act_as: Callable[[int], TestClient], user_id: int
) -> None:
    response = act_as(user_id).get(f"/api/teams/{NANO}/projects")

    assert response.status_code == 200
    body = response.json()
    assert [project["title"] for project in body] == [
        "Filme subțiri de ZnO",
        "Nanostructuri pentru senzori de gaz",
    ]
    assert hours(body[1]) == (120, 4, 116)
    assert hours(body[0]) == (60, 0, 60)
    assert body[1]["team"]["coordinator"]["name"] == "Andrei Rusu"


def test_inactive_projects_are_not_listed(
    act_as: Callable[[int], TestClient], db_session: Session
) -> None:
    db_session.execute(update(Project).where(Project.id == ZNO).values(is_active=False))

    body = act_as(ANDREI).get(f"/api/teams/{NANO}/projects").json()

    assert [project["id"] for project in body] == [SENZORI]


@pytest.mark.parametrize("user_id", [RADU, MIHAI])
def test_non_members_cannot_list_projects(
    act_as: Callable[[int], TestClient], user_id: int
) -> None:
    assert act_as(user_id).get(f"/api/teams/{NANO}/projects").status_code == 403


def test_projects_of_unknown_team_is_404(act_as: Callable[[int], TestClient]) -> None:
    assert act_as(ELENA).get("/api/teams/999/projects").status_code == 404


def test_projects_need_token(real_auth: TestClient) -> None:
    assert real_auth.get(f"/api/teams/{NANO}/projects").status_code == 401
    assert real_auth.get(f"/api/projects/{SENZORI}").status_code == 401


# GET /projects/{projectId} --------------------------------------------------------------------


def test_seed_project_shows_used_and_remaining_hours(act_as: Callable[[int], TestClient]) -> None:
    response = act_as(ANA).get(f"/api/projects/{SENZORI}")

    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "Nanostructuri pentru senzori de gaz"
    assert hours(body) == (120, 4, 116)
    assert body["team"]["id"] == NANO


def test_same_budget_as_my_projects(act_as: Callable[[int], TestClient]) -> None:
    client = act_as(IOANA)

    mine = {project["id"]: project for project in client.get("/api/users/me/projects").json()}

    for project_id in (SENZORI, SIMULARI):
        assert client.get(f"/api/projects/{project_id}").json() == mine[project_id]


@pytest.mark.parametrize(("user_id", "project_id"), [(RADU, SENZORI), (ANA, SIMULARI), (MIHAI, 1)])
def test_non_members_cannot_read_a_project(
    act_as: Callable[[int], TestClient], user_id: int, project_id: int
) -> None:
    assert act_as(user_id).get(f"/api/projects/{project_id}").status_code == 403


def test_unknown_project_is_404(act_as: Callable[[int], TestClient]) -> None:
    assert act_as(ELENA).get("/api/projects/999").status_code == 404


# POST /teams/{teamId}/projects ----------------------------------------------------------------


@pytest.mark.parametrize("user_id", [ANDREI, ELENA])
def test_coordinator_and_admin_create_projects(
    act_as: Callable[[int], TestClient], db_session: Session, user_id: int
) -> None:
    body = {"title": "  Senzori pe bază de grafenă ", "budgetHours": 80.255}

    response = act_as(user_id).post(f"/api/teams/{NANO}/projects", json=body)

    assert response.status_code == 201
    created = response.json()
    assert created["title"] == "Senzori pe bază de grafenă"
    assert hours(created) == (80.26, 0, 80.26)
    assert created["team"]["id"] == NANO
    assert response.headers["Location"].endswith(f"/api/projects/{created['id']}")
    stored = db_session.get(Project, created["id"])
    assert stored is not None
    assert stored.budget_hours == Decimal("80.26")
    assert stored.is_active is True


def test_zero_budget_is_allowed(act_as: Callable[[int], TestClient]) -> None:
    response = act_as(ANDREI).post(
        f"/api/teams/{NANO}/projects", json={"title": "Proiect fără ore", "budgetHours": 0}
    )

    assert response.status_code == 201
    assert hours(response.json()) == (0, 0, 0)


@pytest.mark.parametrize(
    "title", ["Filme subțiri de ZnO", "FILME SUBȚIRI DE ZNO", " filme subțiri de zno "]
)
def test_duplicate_title_in_team_is_409(act_as: Callable[[int], TestClient], title: str) -> None:
    response = act_as(ANDREI).post(
        f"/api/teams/{NANO}/projects", json={"title": title, "budgetHours": 10}
    )

    assert response.status_code == 409
    assert response.json()["code"] == "PROJECT_TITLE_EXISTS"


def test_same_title_in_another_team_is_allowed(act_as: Callable[[int], TestClient]) -> None:
    response = act_as(RADU).post(
        f"/api/teams/{CALCUL}/projects", json={"title": "Filme subțiri de ZnO", "budgetHours": 10}
    )

    assert response.status_code == 201


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"title": "A", "budgetHours": 10}, "title"),
        ({"title": "x" * 201, "budgetHours": 10}, "title"),
        ({"title": "Proiect", "budgetHours": -1}, "budgetHours"),
        ({"title": "Proiect", "budgetHours": 1_000_000}, "budgetHours"),
        ({"title": "Proiect", "budgetHours": "zece"}, "budgetHours"),
        ({"title": "Proiect"}, "budgetHours"),
    ],
)
def test_create_validates_fields(
    act_as: Callable[[int], TestClient], body: dict[str, Any], field: str
) -> None:
    response = act_as(ANDREI).post(f"/api/teams/{NANO}/projects", json=body)

    assert response.status_code == 400
    assert field in {error["field"] for error in response.json()["errors"]}


@pytest.mark.parametrize("user_id", [ANA, RADU, MIHAI])
def test_others_cannot_create_projects(act_as: Callable[[int], TestClient], user_id: int) -> None:
    response = act_as(user_id).post(
        f"/api/teams/{NANO}/projects", json={"title": "Proiect nou", "budgetHours": 10}
    )

    assert response.status_code == 403


def test_create_in_unknown_team_is_404(act_as: Callable[[int], TestClient]) -> None:
    response = act_as(ELENA).post(
        "/api/teams/999/projects", json={"title": "Proiect nou", "budgetHours": 10}
    )

    assert response.status_code == 404


# PUT /projects/{projectId} --------------------------------------------------------------------


def test_coordinator_raises_the_budget(act_as: Callable[[int], TestClient]) -> None:
    body = {"title": "Nanostructuri pentru senzori de gaz", "budgetHours": 150}

    response = act_as(ANDREI).put(f"/api/projects/{SENZORI}", json=body)

    assert response.status_code == 200
    assert hours(response.json()) == (150, 4, 146)
    assert hours(act_as(ANA).get(f"/api/projects/{SENZORI}").json()) == (150, 4, 146)


@pytest.mark.parametrize("budget", [4, 4.0, 10])
def test_budget_can_go_down_to_used_hours(
    act_as: Callable[[int], TestClient], budget: float
) -> None:
    body = {"title": "Nanostructuri pentru senzori de gaz", "budgetHours": budget}

    response = act_as(ANDREI).put(f"/api/projects/{SENZORI}", json=body)

    assert response.status_code == 200
    assert response.json()["remainingHours"] == budget - 4


@pytest.mark.parametrize("budget", [3.99, 0])
def test_budget_below_used_hours_is_422(
    act_as: Callable[[int], TestClient], db_session: Session, budget: float
) -> None:
    body = {"title": "Nanostructuri pentru senzori de gaz", "budgetHours": budget}

    response = act_as(ELENA).put(f"/api/projects/{SENZORI}", json=body)

    assert response.status_code == 422
    assert response.json()["code"] == "BUDGET_BELOW_USED"
    stored = db_session.get(Project, SENZORI)
    assert stored is not None
    assert stored.budget_hours == Decimal(120)


def test_project_without_used_hours_can_go_to_zero(act_as: Callable[[int], TestClient]) -> None:
    body = {"title": "Filme subțiri de ZnO", "budgetHours": 0}

    assert act_as(ANDREI).put(f"/api/projects/{ZNO}", json=body).status_code == 200


def test_coordinator_renames_the_project(act_as: Callable[[int], TestClient]) -> None:
    body = {"title": "Filme subțiri de oxid de zinc", "budgetHours": 60}

    response = act_as(ANDREI).put(f"/api/projects/{ZNO}", json=body)

    assert response.status_code == 200
    assert response.json()["title"] == "Filme subțiri de oxid de zinc"


def test_own_title_with_other_case_is_allowed(act_as: Callable[[int], TestClient]) -> None:
    body = {"title": "FILME SUBȚIRI DE ZNO", "budgetHours": 60}

    assert act_as(ANDREI).put(f"/api/projects/{ZNO}", json=body).status_code == 200


def test_rename_to_another_project_title_is_409(act_as: Callable[[int], TestClient]) -> None:
    body = {"title": "nanostructuri pentru senzori de gaz", "budgetHours": 60}

    response = act_as(ANDREI).put(f"/api/projects/{ZNO}", json=body)

    assert response.status_code == 409
    assert response.json()["code"] == "PROJECT_TITLE_EXISTS"


@pytest.mark.parametrize(
    ("user_id", "project_id"), [(ANA, SENZORI), (RADU, SENZORI), (ANDREI, SIMULARI)]
)
def test_others_cannot_update_projects(
    act_as: Callable[[int], TestClient], user_id: int, project_id: int
) -> None:
    body = {"title": "Titlu nou", "budgetHours": 500}

    assert act_as(user_id).put(f"/api/projects/{project_id}", json=body).status_code == 403


def test_update_unknown_project_is_404(act_as: Callable[[int], TestClient]) -> None:
    body = {"title": "Titlu nou", "budgetHours": 10}

    assert act_as(ELENA).put("/api/projects/999", json=body).status_code == 404


def test_update_validates_fields(act_as: Callable[[int], TestClient]) -> None:
    body = {"title": "Filme subțiri de ZnO", "budgetHours": -5}

    assert act_as(ANDREI).put(f"/api/projects/{ZNO}", json=body).status_code == 400


@pytest.mark.parametrize(
    ("budget", "stored"), [(80.245, "80.25"), (0.005, "0.01"), (12.344, "12.34")]
)
def test_budget_is_rounded_half_up_to_cents(
    act_as: Callable[[int], TestClient], db_session: Session, budget: float, stored: str
) -> None:
    response = act_as(ANDREI).post(
        f"/api/teams/{NANO}/projects", json={"title": "Proiect rotunjit", "budgetHours": budget}
    )

    project = db_session.get(Project, response.json()["id"])
    assert project is not None
    assert project.budget_hours == Decimal(stored)


def test_project_changes_are_committed(
    act_as: Callable[[int], TestClient], db_session: Session
) -> None:
    # `rollback()` anulează doar ce serviciul nu a confirmat cu commit.
    created = act_as(ANDREI).post(
        f"/api/teams/{NANO}/projects", json={"title": "Proiect salvat", "budgetHours": 10}
    )
    act_as(ANDREI).put(
        "/api/projects/1",
        json={"title": "Nanostructuri pentru senzori de gaz", "budgetHours": 150},
    )

    db_session.rollback()
    assert db_session.get(Project, created.json()["id"]) is not None
    project = db_session.get(Project, 1)
    assert project is not None
    assert project.budget_hours == 150
