"""Teste pentru conturile utilizatorilor și roluri: `/users` și `/users/{userId}` (KAN-106)."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.modules.auth.models import RefreshToken
from app.modules.auth.security import hash_token
from app.modules.resources.models import Resource
from app.modules.users.models import User

USERS = "/api/users"
PASSWORD = "Test-RRM-2026!"  # noqa: S105 - parola publică a datelor de test
ELENA, ANDREI, ANA, MIHAI, IOANA, RADU, VLAD = 1, 2, 3, 4, 5, 6, 7
NEW_USER = {
    "name": "Maria Ciobanu",
    "email": "maria.ciobanu@student.usv.ro",
    "role": "STUDENT",
    "password": "Parola-Initiala-1",
}


def account(user_id: int, **changes: Any) -> dict[str, Any]:
    """Corpul `PUT /users/{id}` cu datele din seed, plus modificările date."""
    seed = {
        ANA: ("Ana Popescu", "ana.popescu@student.usv.ro", "STUDENT"),
        IOANA: ("Ioana Dumitru", "ioana.dumitru@student.usv.ro", "STUDENT"),
        ANDREI: ("Andrei Rusu", "andrei.rusu@usv.ro", "RESEARCHER"),
        MIHAI: ("Mihai Ionescu", "mihai.ionescu@usv.ro", "RESOURCE_ADMIN"),
        ELENA: ("Elena Marin", "elena.marin@usv.ro", "SYSTEM_ADMIN"),
    }[user_id]
    body = {"name": seed[0], "email": seed[1], "role": seed[2], "isActive": True}
    return body | changes


@pytest.fixture
def admin(client: TestClient, as_user: Callable[[int], None]) -> TestClient:
    """Clientul în numele Elenei Marin, singurul `SYSTEM_ADMIN` din seed."""
    as_user(ELENA)
    return client


# GET /users -----------------------------------------------------------------------------------


def test_admin_lists_all_users_with_two_factor_state(admin: TestClient) -> None:
    response = admin.get(USERS, params={"size": 100})

    assert response.status_code == 200
    body = response.json()
    assert body["page"] == {"page": 0, "size": 100, "totalElements": 7, "totalPages": 1}
    names = [user["name"] for user in body["content"]]
    assert names == sorted(names)
    ioana = next(user for user in body["content"] if user["id"] == IOANA)
    assert ioana["twoFactorEnabled"] is False
    assert ioana["isActive"] is True
    assert [team["name"] for team in ioana["teams"]] == [
        "Grupul de Calcul Științific",
        "Laboratorul de Nanomateriale",
    ]
    assert ioana["teams"][1]["coordinator"]["name"] == "Andrei Rusu"
    ana = next(user for user in body["content"] if user["id"] == ANA)
    assert ana["twoFactorEnabled"] is True
    assert "password" not in response.text.lower()
    assert "argon2" not in response.text


def test_admin_search_role_and_paging(admin: TestClient) -> None:
    by_text = admin.get(USERS, params={"q": "  STUDENT.usv "}).json()
    by_role = admin.get(USERS, params=[("role", "RESOURCE_ADMIN"), ("role", "SYSTEM_ADMIN")])
    paged = admin.get(USERS, params={"size": 2, "page": 1, "sort": "id,desc"}).json()

    assert {user["id"] for user in by_text["content"]} == {ANA, IOANA}
    assert [user["id"] for user in by_role.json()["content"]] == [ELENA, MIHAI, VLAD]
    assert [user["id"] for user in paged["content"]] == [5, 4]
    assert paged["page"]["totalPages"] == 4


def test_admin_filters_on_state(admin: TestClient, db_session: Session) -> None:
    db_session.execute(update(User).where(User.id == IOANA).values(is_active=False))

    inactive = admin.get(USERS, params={"active": "false"}).json()
    active = admin.get(USERS, params={"active": "true"}).json()

    assert [user["id"] for user in inactive["content"]] == [IOANA]
    assert IOANA not in {user["id"] for user in active["content"]}


@pytest.mark.parametrize("user_id", [ANDREI, MIHAI])
def test_search_roles_see_only_active_accounts_without_two_factor(
    client: TestClient, as_user: Callable[[int], None], db_session: Session, user_id: int
) -> None:
    db_session.execute(update(User).where(User.id == IOANA).values(is_active=False))
    as_user(user_id)

    # `active=false` este ignorat: căutarea arată doar conturile active.
    body = client.get(USERS, params={"active": "false", "size": 100}).json()

    assert IOANA not in {user["id"] for user in body["content"]}
    assert body["page"]["totalElements"] == 6
    assert all(user["twoFactorEnabled"] is None for user in body["content"])


def test_student_cannot_list_users(client: TestClient, as_user: Callable[[int], None]) -> None:
    as_user(ANA)

    response = client.get(USERS)

    assert response.status_code == 403
    assert response.json()["code"] == "ACCESS_DENIED"


@pytest.mark.parametrize(
    "params", [{"sort": "password,asc"}, {"size": "0"}, {"page": "-1"}, {"role": "ROOT"}]
)
def test_invalid_list_parameters(admin: TestClient, params: dict[str, str]) -> None:
    assert admin.get(USERS, params=params).status_code == 400


def test_users_need_token(real_auth: TestClient) -> None:
    assert real_auth.get(USERS).status_code == 401


# POST /users ----------------------------------------------------------------------------------


def test_admin_creates_active_account_without_two_factor(
    admin: TestClient, db_session: Session
) -> None:
    response = admin.post(USERS, json=NEW_USER)

    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "Maria Ciobanu"
    assert body["role"] == "STUDENT"
    assert body["isActive"] is True
    assert body["twoFactorEnabled"] is False
    assert body["teams"] == []
    assert response.headers["Location"].endswith(f"/api/users/{body['id']}")
    stored = db_session.get(User, body["id"])
    assert stored is not None
    assert stored.password_hash.startswith("$argon2")
    assert NEW_USER["password"] not in stored.password_hash
    assert NEW_USER["password"] not in response.text


def test_created_account_can_log_in(admin: TestClient) -> None:
    admin.post(USERS, json=NEW_USER)

    login = admin.post(
        "/api/auth/login", json={"email": NEW_USER["email"], "password": NEW_USER["password"]}
    )

    assert login.status_code == 200
    assert login.json()["status"] == "AUTHENTICATED"


@pytest.mark.parametrize(
    "email", ["IOANA.Dumitru@student.usv.ro", " ioana.dumitru@student.usv.ro"]
)
def test_duplicate_email_ignores_case(admin: TestClient, email: str) -> None:
    response = admin.post(USERS, json=NEW_USER | {"email": email})

    assert response.status_code == 409
    assert response.json()["code"] == "EMAIL_EXISTS"


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"name": " A "}, "name"),
        ({"email": "fara-arond"}, "email"),
        ({"password": "scurta"}, "password"),
        ({"role": "ROOT"}, "role"),
    ],
)
def test_create_validates_fields(admin: TestClient, change: dict[str, str], field: str) -> None:
    response = admin.post(USERS, json=NEW_USER | change)

    assert response.status_code == 400
    assert field in {error["field"] for error in response.json()["errors"]}


@pytest.mark.parametrize("user_id", [MIHAI, ANDREI, ANA])
def test_only_system_admin_creates_accounts(
    client: TestClient, as_user: Callable[[int], None], user_id: int
) -> None:
    as_user(user_id)

    assert client.post(USERS, json=NEW_USER).status_code == 403


# GET /users/{userId} --------------------------------------------------------------------------


def test_admin_reads_one_account(admin: TestClient) -> None:
    response = admin.get(f"{USERS}/{RADU}")

    assert response.status_code == 200
    assert response.json()["name"] == "Radu Stan"
    assert response.json()["teams"][0]["coordinator"]["id"] == RADU


def test_unknown_account_is_404(admin: TestClient) -> None:
    assert admin.get(f"{USERS}/999").status_code == 404


def test_only_system_admin_reads_an_account(client: TestClient) -> None:
    assert client.get(f"{USERS}/{IOANA}").status_code == 403


# PUT /users/{userId} --------------------------------------------------------------------------


def test_admin_changes_name_email_and_role(admin: TestClient) -> None:
    body = account(IOANA, name="Ioana M. Dumitru", email="ioana.m@usv.ro", role="RESEARCHER")

    response = admin.put(f"{USERS}/{IOANA}", json=body)

    assert response.status_code == 200
    assert response.json()["role"] == "RESEARCHER"
    assert response.json()["email"] == "ioana.m@usv.ro"
    assert admin.get(f"{USERS}/{IOANA}").json()["name"] == "Ioana M. Dumitru"


def test_same_email_with_other_case_is_not_a_conflict(admin: TestClient) -> None:
    body = account(IOANA, email="Ioana.Dumitru@student.usv.ro")

    assert admin.put(f"{USERS}/{IOANA}", json=body).status_code == 200


def test_email_of_another_account_is_a_conflict(admin: TestClient) -> None:
    response = admin.put(
        f"{USERS}/{IOANA}", json=account(IOANA, email="ANA.popescu@student.usv.ro")
    )

    assert response.status_code == 409
    assert response.json()["code"] == "EMAIL_EXISTS"


def test_deactivation_closes_sessions_and_blocks_login(
    admin: TestClient, db_session: Session
) -> None:
    now = datetime.now(UTC)
    db_session.add(
        RefreshToken(
            user_id=IOANA,
            token_hash=hash_token("sesiune-ioana"),
            expires_at=now + timedelta(hours=1),
        )
    )
    db_session.flush()

    response = admin.put(f"{USERS}/{IOANA}", json=account(IOANA, isActive=False))

    assert response.status_code == 200
    assert response.json()["isActive"] is False
    open_sessions = db_session.scalars(
        select(RefreshToken).where(
            RefreshToken.user_id == IOANA, RefreshToken.revoked_at.is_(None)
        )
    ).all()
    assert open_sessions == []
    login = admin.post(
        "/api/auth/login", json={"email": "ioana.dumitru@student.usv.ro", "password": PASSWORD}
    )
    assert login.status_code == 401


def test_reactivation_allows_login_again(admin: TestClient) -> None:
    admin.put(f"{USERS}/{IOANA}", json=account(IOANA, isActive=False))

    admin.put(f"{USERS}/{IOANA}", json=account(IOANA, isActive=True))
    login = admin.post(
        "/api/auth/login", json={"email": "ioana.dumitru@student.usv.ro", "password": PASSWORD}
    )

    assert login.status_code == 200


@pytest.mark.parametrize(
    ("user_id", "change"),
    [
        (ANDREI, {"role": "STUDENT"}),  # coordonează echipa 1
        (ANDREI, {"isActive": False}),
        (MIHAI, {"role": "STUDENT"}),  # administrează resurse
        (MIHAI, {"isActive": False}),
    ],
)
def test_user_with_responsibilities_keeps_role_and_state(
    admin: TestClient, user_id: int, change: dict[str, Any]
) -> None:
    response = admin.put(f"{USERS}/{user_id}", json=account(user_id, **change))

    assert response.status_code == 422
    assert response.json()["code"] == "USER_HAS_RESPONSIBILITIES"


def test_user_with_responsibilities_can_change_name(admin: TestClient) -> None:
    response = admin.put(f"{USERS}/{MIHAI}", json=account(MIHAI, name="Mihai I. Ionescu"))

    assert response.status_code == 200


def test_deleted_resources_are_not_responsibilities(
    admin: TestClient, db_session: Session
) -> None:
    db_session.execute(
        update(Resource)
        .where(Resource.administrator_id == VLAD)
        .values(deleted_at=datetime.now(UTC))
    )
    body = {"name": "Vlad Popa", "email": "vlad.popa@usv.ro", "role": "STUDENT", "isActive": True}

    assert admin.put(f"{USERS}/{VLAD}", json=body).status_code == 200


@pytest.mark.parametrize("change", [{"role": "RESEARCHER"}, {"isActive": False}])
def test_last_system_admin_keeps_role_and_state(admin: TestClient, change: dict[str, Any]) -> None:
    response = admin.put(f"{USERS}/{ELENA}", json=account(ELENA, **change))

    assert response.status_code == 422
    assert response.json()["code"] == "LAST_SYSTEM_ADMIN"


def test_system_admin_can_step_down_when_another_exists(admin: TestClient) -> None:
    admin.put(f"{USERS}/{IOANA}", json=account(IOANA, role="SYSTEM_ADMIN"))

    response = admin.put(f"{USERS}/{ELENA}", json=account(ELENA, role="RESEARCHER"))

    assert response.status_code == 200


def test_update_unknown_account_is_404(admin: TestClient) -> None:
    assert admin.put(f"{USERS}/999", json=account(IOANA)).status_code == 404


def test_only_system_admin_updates_accounts(client: TestClient) -> None:
    assert client.put(f"{USERS}/{IOANA}", json=account(IOANA)).status_code == 403


# Salvarea în baza de date ---------------------------------------------------------------------
# În teste, `rollback()` anulează doar ce serviciul nu a confirmat cu commit; fără commit, în
# aplicație sesiunea se închide cu rollback, iar contul nu se mai găsește la cererea următoare.


def test_created_account_is_committed(admin: TestClient, db_session: Session) -> None:
    response = admin.post(USERS, json=NEW_USER)

    db_session.rollback()
    assert db_session.get(User, response.json()["id"]) is not None


def test_account_changes_are_committed(admin: TestClient, db_session: Session) -> None:
    admin.put(f"{USERS}/{ANA}", json=account(ANA, role="RESEARCHER", isActive=False))

    db_session.rollback()
    ana = db_session.get(User, ANA)
    assert ana is not None
    assert (ana.role, ana.is_active) == ("RESEARCHER", False)
