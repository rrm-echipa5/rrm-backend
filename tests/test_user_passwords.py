"""Parolele triviale sunt refuzate la crearea unui cont (KAN-251)."""

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from app.modules.users.passwords import weak_password_reason

ELENA = 1
NEW_USER = {
    "name": "Cont Nou",
    "email": "cont.nou@usv.ro",
    "role": "STUDENT",
}


@pytest.mark.parametrize(
    ("password", "message"),
    [
        ("aaaaaaaa", "Parola trebuie să aibă cel puțin 5 caractere diferite."),
        ("abababab", "Parola trebuie să aibă cel puțin 5 caractere diferite."),
        ("12345678", "Parola este prea des folosită sau prea ușor de ghicit."),
        ("abcdefgh", "Parola este prea des folosită sau prea ușor de ghicit."),
        ("Password123", "Parola este prea des folosită sau prea ușor de ghicit."),
        ("Cont.Nou-2026", "Parola nu poate conține adresa de e-mail."),
    ],
)
def test_trivial_passwords_are_refused(
    client: TestClient, as_user: Callable[[int], None], password: str, message: str
) -> None:
    as_user(ELENA)

    response = client.post("/api/users", json=NEW_USER | {"password": password})

    assert response.status_code == 400
    assert {"field": "password", "message": message} in response.json()["errors"]


def test_a_reasonable_password_is_accepted(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(ELENA)

    response = client.post("/api/users", json=NEW_USER | {"password": "Cerc-Albastru-42"})

    assert response.status_code == 201


def test_seed_password_is_not_weak() -> None:
    assert weak_password_reason("Test-RRM-2026!", "ana.popescu@student.usv.ro") is None
