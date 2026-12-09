"""Teste pentru echipe și membri: `/teams`, `/teams/{id}`, `/teams/{id}/members` (KAN-109)."""

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.modules.projects.models import Project, Team, TeamMember
from app.modules.users.models import User

TEAMS = "/api/teams"
ELENA, ANDREI, ANA, MIHAI, IOANA, RADU, VLAD = 1, 2, 3, 4, 5, 6, 7
NANO, CALCUL = 1, 2  # Laboratorul de Nanomateriale (Andrei), Grupul de Calcul Științific (Radu)


@pytest.fixture
def act_as(client: TestClient, as_user: Callable[[int], None]) -> Callable[[int], TestClient]:
    """Clientul în numele utilizatorului dat."""

    def switch(user_id: int) -> TestClient:
        as_user(user_id)
        return client

    return switch


def member_ids(db_session: Session, team_id: int) -> set[int]:
    return set(db_session.scalars(select(TeamMember.user_id).where(TeamMember.team_id == team_id)))


# GET /teams -----------------------------------------------------------------------------------


def test_admin_lists_all_teams_with_counts(act_as: Callable[[int], TestClient]) -> None:
    response = act_as(ELENA).get(TEAMS)

    assert response.status_code == 200
    body = response.json()
    assert body["page"] == {"page": 0, "size": 20, "totalElements": 2, "totalPages": 1}
    assert [team["name"] for team in body["content"]] == [
        "Grupul de Calcul Științific",
        "Laboratorul de Nanomateriale",
    ]
    nano = body["content"][1]
    assert nano["coordinator"] == {
        "id": ANDREI,
        "name": "Andrei Rusu",
        "email": "andrei.rusu@usv.ro",
    }
    assert nano["membersCount"] == 3
    assert nano["projectsCount"] == 2


def test_inactive_projects_are_not_counted(
    act_as: Callable[[int], TestClient], db_session: Session
) -> None:
    db_session.execute(update(Project).where(Project.id == 2).values(is_active=False))

    nano = act_as(ELENA).get(TEAMS, params={"q": "nano"}).json()["content"][0]

    assert nano["projectsCount"] == 1


def test_researcher_sees_only_own_teams(act_as: Callable[[int], TestClient]) -> None:
    body = act_as(RADU).get(TEAMS).json()

    assert [team["id"] for team in body["content"]] == [CALCUL]
    assert body["page"]["totalElements"] == 1


def test_search_and_sort(act_as: Callable[[int], TestClient]) -> None:
    client = act_as(ELENA)

    found = client.get(TEAMS, params={"q": "  CALCUL "}).json()["content"]
    by_id = client.get(TEAMS, params={"sort": "id,desc"}).json()["content"]
    paged = client.get(TEAMS, params={"size": 1, "page": 1, "sort": "createdAt"}).json()

    assert [team["id"] for team in found] == [CALCUL]
    assert [team["id"] for team in by_id] == [CALCUL, NANO]
    assert paged["page"]["totalPages"] == 2
    assert len(paged["content"]) == 1


@pytest.mark.parametrize("user_id", [ANA, MIHAI])
def test_students_and_resource_admins_cannot_list(
    act_as: Callable[[int], TestClient], user_id: int
) -> None:
    response = act_as(user_id).get(TEAMS)

    assert response.status_code == 403
    assert response.json()["code"] == "ACCESS_DENIED"


@pytest.mark.parametrize("params", [{"sort": "coordinator"}, {"size": "0"}, {"page": "-1"}])
def test_invalid_list_parameters(act_as: Callable[[int], TestClient], params: Any) -> None:
    assert act_as(ELENA).get(TEAMS, params=params).status_code == 400


def test_teams_need_token(real_auth: TestClient) -> None:
    assert real_auth.get(TEAMS).status_code == 401
    assert real_auth.post(TEAMS, json={"name": "Echipă"}).status_code == 401


# GET /teams/{teamId} --------------------------------------------------------------------------


@pytest.mark.parametrize("user_id", [ELENA, ANDREI, ANA, IOANA])
def test_members_and_admin_read_the_team(
    act_as: Callable[[int], TestClient], user_id: int
) -> None:
    response = act_as(user_id).get(f"{TEAMS}/{NANO}")

    assert response.status_code == 200
    body = response.json()
    assert body["coordinator"]["id"] == ANDREI
    assert [(m["user"]["name"], m["role"], m["coordinator"]) for m in body["members"]] == [
        ("Ana Popescu", "STUDENT", False),
        ("Andrei Rusu", "RESEARCHER", True),
        ("Ioana Dumitru", "STUDENT", False),
    ]
    assert all("joinedAt" in member for member in body["members"])
    project = body["projects"][1]
    assert project["title"] == "Nanostructuri pentru senzori de gaz"
    assert (project["budgetHours"], project["usedHours"], project["remainingHours"]) == (
        120,
        4,
        116,
    )
    assert project["team"]["coordinator"]["id"] == ANDREI


@pytest.mark.parametrize("user_id", [RADU, MIHAI])
def test_non_members_cannot_read_the_team(
    act_as: Callable[[int], TestClient], user_id: int
) -> None:
    assert act_as(user_id).get(f"{TEAMS}/{NANO}").status_code == 403


def test_unknown_team_is_404(act_as: Callable[[int], TestClient]) -> None:
    assert act_as(ELENA).get(f"{TEAMS}/999").status_code == 404
    assert act_as(ANA).get(f"{TEAMS}/999").status_code == 404


# POST /teams ----------------------------------------------------------------------------------


def test_researcher_creates_team_and_becomes_coordinator(
    act_as: Callable[[int], TestClient], db_session: Session
) -> None:
    # `coordinatorId` este ignorat când creează un cercetător.
    response = act_as(RADU).post(
        TEAMS, json={"name": "  Grupul de Optică  ", "coordinatorId": ANDREI}
    )

    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "Grupul de Optică"
    assert body["coordinator"]["id"] == RADU
    assert [(m["user"]["id"], m["coordinator"]) for m in body["members"]] == [(RADU, True)]
    assert body["projects"] == []
    assert response.headers["Location"].endswith(f"/api/teams/{body['id']}")
    assert member_ids(db_session, body["id"]) == {RADU}


def test_admin_creates_team_for_a_researcher(
    act_as: Callable[[int], TestClient], db_session: Session
) -> None:
    response = act_as(ELENA).post(
        TEAMS, json={"name": "Grupul de Optică", "coordinatorId": ANDREI}
    )

    assert response.status_code == 201
    assert response.json()["coordinator"]["id"] == ANDREI
    assert member_ids(db_session, response.json()["id"]) == {ANDREI}


def test_admin_must_choose_the_coordinator(act_as: Callable[[int], TestClient]) -> None:
    response = act_as(ELENA).post(TEAMS, json={"name": "Grupul de Optică"})

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "coordinatorId"


@pytest.mark.parametrize("coordinator_id", [IOANA, MIHAI, ELENA, 999])
def test_coordinator_must_be_a_researcher(
    act_as: Callable[[int], TestClient], coordinator_id: int
) -> None:
    response = act_as(ELENA).post(
        TEAMS, json={"name": "Grupul de Optică", "coordinatorId": coordinator_id}
    )

    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_ROLE"


def test_inactive_researcher_cannot_coordinate(
    act_as: Callable[[int], TestClient], db_session: Session
) -> None:
    db_session.execute(update(User).where(User.id == RADU).values(is_active=False))

    response = act_as(ELENA).post(TEAMS, json={"name": "Grupul de Optică", "coordinatorId": RADU})

    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_ROLE"


@pytest.mark.parametrize("name", ["Laboratorul de Nanomateriale", "LABORATORUL de nanomateriale "])
def test_duplicate_name_is_409(act_as: Callable[[int], TestClient], name: str) -> None:
    response = act_as(RADU).post(TEAMS, json={"name": name})

    assert response.status_code == 409
    assert response.json()["code"] == "TEAM_NAME_EXISTS"


@pytest.mark.parametrize("name", ["A", " A ", "x" * 151])
def test_name_length_is_validated(act_as: Callable[[int], TestClient], name: str) -> None:
    response = act_as(RADU).post(TEAMS, json={"name": name})

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "name"


@pytest.mark.parametrize("user_id", [ANA, MIHAI])
def test_other_roles_cannot_create(act_as: Callable[[int], TestClient], user_id: int) -> None:
    assert act_as(user_id).post(TEAMS, json={"name": "Grupul de Optică"}).status_code == 403


# PUT /teams/{teamId} --------------------------------------------------------------------------


def test_coordinator_renames_the_team(act_as: Callable[[int], TestClient]) -> None:
    response = act_as(ANDREI).put(f"{TEAMS}/{NANO}", json={"name": "Laboratorul de Nanostructuri"})

    assert response.status_code == 200
    assert response.json()["name"] == "Laboratorul de Nanostructuri"
    assert response.json()["projects"][0]["team"]["name"] == "Laboratorul de Nanostructuri"


def test_same_name_with_other_case_is_allowed(act_as: Callable[[int], TestClient]) -> None:
    body = {"name": "LABORATORUL DE NANOMATERIALE", "coordinatorId": ANDREI}

    assert act_as(ANDREI).put(f"{TEAMS}/{NANO}", json=body).status_code == 200


def test_rename_to_another_team_name_is_409(act_as: Callable[[int], TestClient]) -> None:
    response = act_as(ANDREI).put(f"{TEAMS}/{NANO}", json={"name": "grupul de calcul științific"})

    assert response.status_code == 409
    assert response.json()["code"] == "TEAM_NAME_EXISTS"


def test_coordinator_cannot_change_the_coordinator(act_as: Callable[[int], TestClient]) -> None:
    body = {"name": "Laboratorul de Nanomateriale", "coordinatorId": RADU}

    assert act_as(ANDREI).put(f"{TEAMS}/{NANO}", json=body).status_code == 403


def test_admin_changes_the_coordinator_who_becomes_member(
    act_as: Callable[[int], TestClient], db_session: Session
) -> None:
    body = {"name": "Laboratorul de Nanomateriale", "coordinatorId": RADU}

    response = act_as(ELENA).put(f"{TEAMS}/{NANO}", json=body)

    assert response.status_code == 200
    assert response.json()["coordinator"]["id"] == RADU
    coordinators = [m["user"]["id"] for m in response.json()["members"] if m["coordinator"]]
    assert coordinators == [RADU]
    # Fostul coordonator rămâne membru; doar noul coordonator administrează echipa.
    assert member_ids(db_session, NANO) == {ANDREI, ANA, IOANA, RADU}
    team = db_session.get(Team, NANO)
    assert team is not None
    assert team.coordinator_id == RADU
    assert act_as(ANDREI).put(f"{TEAMS}/{NANO}", json={"name": "Alt nume"}).status_code == 403


def test_new_coordinator_already_member_is_not_added_twice(
    act_as: Callable[[int], TestClient], db_session: Session
) -> None:
    act_as(ELENA).post(f"{TEAMS}/{CALCUL}/members", json={"userId": ANDREI})

    body = {"name": "Grupul de Calcul Științific", "coordinatorId": ANDREI}
    response = act_as(ELENA).put(f"{TEAMS}/{CALCUL}", json=body)

    assert response.status_code == 200
    assert member_ids(db_session, CALCUL) == {RADU, IOANA, ANDREI}


@pytest.mark.parametrize("coordinator_id", [IOANA, MIHAI, 999])
def test_new_coordinator_must_be_a_researcher(
    act_as: Callable[[int], TestClient], coordinator_id: int
) -> None:
    body = {"name": "Laboratorul de Nanomateriale", "coordinatorId": coordinator_id}

    response = act_as(ELENA).put(f"{TEAMS}/{NANO}", json=body)

    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_ROLE"


@pytest.mark.parametrize("user_id", [RADU, ANA])
def test_others_cannot_update(act_as: Callable[[int], TestClient], user_id: int) -> None:
    response = act_as(user_id).put(f"{TEAMS}/{NANO}", json={"name": "Alt nume"})

    assert response.status_code == 403


def test_update_unknown_team_is_404(act_as: Callable[[int], TestClient]) -> None:
    assert act_as(ELENA).put(f"{TEAMS}/999", json={"name": "Alt nume"}).status_code == 404


# POST /teams/{teamId}/members -----------------------------------------------------------------


@pytest.mark.parametrize("user_id", [ANDREI, ELENA])
def test_coordinator_and_admin_add_members(
    act_as: Callable[[int], TestClient], db_session: Session, user_id: int
) -> None:
    response = act_as(user_id).post(f"{TEAMS}/{NANO}/members", json={"userId": RADU})

    assert response.status_code == 201
    body = response.json()
    assert body["user"]["id"] == RADU
    assert body["role"] == "RESEARCHER"
    assert body["coordinator"] is False
    assert response.headers["Location"].endswith(f"/api/teams/{NANO}/members/{RADU}")
    assert RADU in member_ids(db_session, NANO)


def test_new_member_sees_the_team_in_profile(act_as: Callable[[int], TestClient]) -> None:
    act_as(RADU).post(f"{TEAMS}/{CALCUL}/members", json={"userId": ANA})

    teams = act_as(ANA).get("/api/users/me").json()["teams"]

    assert CALCUL in {team["id"] for team in teams}


@pytest.mark.parametrize("user_id", [999])
def test_unknown_user_is_422(act_as: Callable[[int], TestClient], user_id: int) -> None:
    response = act_as(ANDREI).post(f"{TEAMS}/{NANO}/members", json={"userId": user_id})

    assert response.status_code == 422
    assert response.json()["code"] == "USER_NOT_FOUND"


def test_inactive_user_is_422(act_as: Callable[[int], TestClient], db_session: Session) -> None:
    db_session.execute(update(User).where(User.id == RADU).values(is_active=False))

    response = act_as(ANDREI).post(f"{TEAMS}/{NANO}/members", json={"userId": RADU})

    assert response.status_code == 422
    assert response.json()["code"] == "USER_NOT_FOUND"


@pytest.mark.parametrize("user_id", [MIHAI, ELENA])
def test_admins_cannot_be_members(act_as: Callable[[int], TestClient], user_id: int) -> None:
    response = act_as(ANDREI).post(f"{TEAMS}/{NANO}/members", json={"userId": user_id})

    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_ROLE"


@pytest.mark.parametrize("user_id", [ANA, ANDREI])
def test_existing_member_is_409(act_as: Callable[[int], TestClient], user_id: int) -> None:
    response = act_as(ANDREI).post(f"{TEAMS}/{NANO}/members", json={"userId": user_id})

    assert response.status_code == 409
    assert response.json()["code"] == "MEMBER_EXISTS"


@pytest.mark.parametrize("user_id", [RADU, ANA, MIHAI])
def test_others_cannot_add_members(act_as: Callable[[int], TestClient], user_id: int) -> None:
    response = act_as(user_id).post(f"{TEAMS}/{NANO}/members", json={"userId": VLAD})

    assert response.status_code == 403


def test_add_member_to_unknown_team_is_404(act_as: Callable[[int], TestClient]) -> None:
    assert act_as(ELENA).post(f"{TEAMS}/999/members", json={"userId": RADU}).status_code == 404


def test_add_member_validates_body(act_as: Callable[[int], TestClient]) -> None:
    assert act_as(ANDREI).post(f"{TEAMS}/{NANO}/members", json={}).status_code == 400
    assert act_as(ANDREI).post(f"{TEAMS}/{NANO}/members", json={"userId": 0}).status_code == 400


# DELETE /teams/{teamId}/members/{userId} ------------------------------------------------------


@pytest.mark.parametrize("user_id", [ANDREI, ELENA])
def test_coordinator_and_admin_remove_members(
    act_as: Callable[[int], TestClient], db_session: Session, user_id: int
) -> None:
    response = act_as(user_id).delete(f"{TEAMS}/{NANO}/members/{IOANA}")

    assert response.status_code == 204
    assert member_ids(db_session, NANO) == {ANDREI, ANA}
    # Ioana rămâne în cealaltă echipă.
    assert IOANA in member_ids(db_session, CALCUL)


def test_removed_member_loses_access(act_as: Callable[[int], TestClient]) -> None:
    act_as(ANDREI).delete(f"{TEAMS}/{NANO}/members/{IOANA}")

    assert act_as(IOANA).get(f"{TEAMS}/{NANO}").status_code == 403


def test_coordinator_cannot_be_removed(act_as: Callable[[int], TestClient]) -> None:
    response = act_as(ELENA).delete(f"{TEAMS}/{NANO}/members/{ANDREI}")

    assert response.status_code == 409
    assert response.json()["code"] == "INVALID_STATE"


def test_removing_a_non_member_is_404(act_as: Callable[[int], TestClient]) -> None:
    assert act_as(ANDREI).delete(f"{TEAMS}/{NANO}/members/{RADU}").status_code == 404
    assert act_as(ELENA).delete(f"{TEAMS}/999/members/{RADU}").status_code == 404


@pytest.mark.parametrize("user_id", [RADU, ANA, MIHAI])
def test_others_cannot_remove_members(act_as: Callable[[int], TestClient], user_id: int) -> None:
    assert act_as(user_id).delete(f"{TEAMS}/{NANO}/members/{IOANA}").status_code == 403


def test_created_team_is_committed(
    act_as: Callable[[int], TestClient], db_session: Session
) -> None:
    # `rollback()` anulează doar ce serviciul nu a confirmat; fără commit, echipa s-ar pierde.
    response = act_as(RADU).post(TEAMS, json={"name": "Grupul de Optică"})

    db_session.rollback()
    assert db_session.get(Team, response.json()["id"]) is not None
    assert member_ids(db_session, response.json()["id"]) == {RADU}
