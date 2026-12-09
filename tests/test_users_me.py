"""Teste pentru `GET /users/me` și `GET /users/me/projects` (KAN-67)."""

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.modules.projects.models import Project
from app.modules.reservations.models import Reservation

ME = "/api/users/me"
MY_PROJECTS = "/api/users/me/projects"
ANDREI = {"id": 2, "name": "Andrei Rusu", "email": "andrei.rusu@usv.ro"}
RADU = {"id": 6, "name": "Radu Stan", "email": "radu.stan@usv.ro"}
NANO_TEAM = {"id": 1, "name": "Laboratorul de Nanomateriale", "coordinator": ANDREI}
HPC_TEAM = {"id": 2, "name": "Grupul de Calcul Științific", "coordinator": RADU}


def project(body: list[dict[str, Any]], project_id: int) -> dict[str, Any]:
    return next(item for item in body if item["id"] == project_id)


# GET /users/me --------------------------------------------------------------------------------


def test_profile_of_student_with_two_teams(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(5)

    response = client.get(ME)

    assert response.status_code == 200
    assert response.json() == {
        "id": 5,
        "name": "Ioana Dumitru",
        "email": "ioana.dumitru@student.usv.ro",
        "role": "STUDENT",
        "twoFactorEnabled": False,
        # După numele echipei.
        "teams": [HPC_TEAM, NANO_TEAM],
    }


def test_profile_shows_two_factor_state(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(3)

    body = client.get(ME).json()

    assert body["name"] == "Ana Popescu"
    assert body["twoFactorEnabled"] is True
    assert body["teams"] == [NANO_TEAM]


def test_profile_of_user_without_teams(client: TestClient) -> None:
    body = client.get(ME).json()

    assert body["id"] == 4
    assert body["role"] == "RESOURCE_ADMIN"
    assert body["teams"] == []


def test_profile_has_no_secrets(client: TestClient, as_user: Callable[[int], None]) -> None:
    as_user(3)

    text = client.get(ME).text

    assert "argon2" not in text
    assert "MFRGGZDFMZTWQ2LK" not in text
    assert "password" not in text.lower()


def test_profile_needs_token(real_auth: TestClient) -> None:
    response = real_auth.get(ME)

    assert response.status_code == 401
    assert response.json()["code"] == "TOKEN_INVALID"


# GET /users/me/projects -----------------------------------------------------------------------


def test_projects_of_all_teams_of_the_user_with_hours(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(5)

    response = client.get(MY_PROJECTS)

    assert response.status_code == 200
    body = response.json()
    assert [item["title"] for item in body] == [
        "Filme subțiri de ZnO",
        "Nanostructuri pentru senzori de gaz",
        "Simulări de dinamică moleculară",
    ]
    assert project(body, 1) == {
        "id": 1,
        "title": "Nanostructuri pentru senzori de gaz",
        "team": NANO_TEAM,
        "budgetHours": 120.0,
        # 1041 COMPLETED (2 h) + 1046 CONFIRMED (2 h); anulările și cererile în așteptare nu.
        "usedHours": 4.0,
        "remainingHours": 116.0,
    }
    assert project(body, 3)["team"] == HPC_TEAM
    assert project(body, 3)["remainingHours"] == 188.0


def test_projects_only_of_the_users_teams(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(6)  # Radu: doar echipa 2

    body = client.get(MY_PROJECTS).json()

    assert [item["id"] for item in body] == [3]


@pytest.mark.parametrize(
    ("status", "used"),
    [
        ("CONFIRMED", 6.0),
        ("IN_PROGRESS", 6.0),
        ("COMPLETED", 6.0),
        ("PENDING", 4.0),
        ("PENDING_ADMIN", 4.0),
        ("REJECTED", 4.0),
    ],
)
def test_used_hours_count_only_confirmed_in_progress_and_completed(
    client: TestClient,
    as_user: Callable[[int], None],
    db_session: Session,
    status: str,
    used: float,
) -> None:
    # Cererea 1042 (2 h, proiectul 1) primește statusul dat. Anulările (1040 CANCELLED,
    # 1047 AUTO_CANCELLED) sunt deja în datele de test și nu se numără în cele 4 ore de bază.
    db_session.execute(update(Reservation).where(Reservation.id == 1042).values(status=status))
    as_user(3)

    nano = project(client.get(MY_PROJECTS).json(), 1)

    assert nano["usedHours"] == used
    assert nano["remainingHours"] == 120.0 - used


def test_inactive_projects_are_not_listed(
    client: TestClient, as_user: Callable[[int], None], db_session: Session
) -> None:
    db_session.execute(update(Project).where(Project.id == 2).values(is_active=False))
    as_user(3)

    body = client.get(MY_PROJECTS).json()

    assert [item["id"] for item in body] == [1]


def test_student_without_teams_gets_empty_list(
    client: TestClient, as_user: Callable[[int], None], db_session: Session
) -> None:
    db_session.execute(update(Project).values(is_active=False))
    as_user(5)

    assert client.get(MY_PROJECTS).json() == []


@pytest.mark.parametrize("user_id", [4, 1])
def test_admins_have_no_projects_list(
    client: TestClient, as_user: Callable[[int], None], user_id: int
) -> None:
    as_user(user_id)

    response = client.get(MY_PROJECTS)

    assert response.status_code == 403
    assert response.json()["code"] == "ACCESS_DENIED"


def test_projects_need_token(real_auth: TestClient) -> None:
    assert real_auth.get(MY_PROJECTS).status_code == 401
