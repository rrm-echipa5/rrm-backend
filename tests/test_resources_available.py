from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

# Datele de test (db/seed.sql): pe microscopul SEM (7), cererea 1042 a Anei (PENDING_ADMIN,
# 12.11 10-12), rezervarea 1046 (CONFIRMED, 13.11 9-11), calibrarea programată 31
# (20.11 08:00 - 21.11 18:00) și mentenanța 30, încheiată (3.11 08-17). Cererea 1045 pentru
# TEM (9) e respinsă, iar rezervarea 1047 din sala de seminar (11) e anulată.
SEM = 7
TEM = 9
ROOM = 11
RAMAN = 12
STUDENT_ANA = 3
URL = "/api/resources/available"


def interval(start: str, end: str, **extra: Any) -> dict[str, Any]:
    return {"start": f"2026-11-{start}+02:00", "end": f"2026-11-{end}+02:00", **extra}


def search(client: TestClient, params: dict[str, Any]) -> dict[str, Any]:
    response = client.get(URL, params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def ids(body: dict[str, Any]) -> set[int]:
    return {item["id"] for item in body["content"]}


def assert_validation_error(response: Any, field: str) -> None:
    assert response.status_code == 400, response.text
    body = response.json()
    assert body["code"] == "VALIDATION_FAILED"
    assert field in [error["field"] for error in body["errors"]]


def test_pending_request_makes_the_resource_unavailable(client: TestClient) -> None:
    found = ids(search(client, interval("12T11:00", "12T13:00")))

    assert SEM not in found
    assert {TEM, ROOM, RAMAN} <= found


def test_confirmed_reservation_makes_the_resource_unavailable(client: TestClient) -> None:
    assert SEM not in ids(search(client, interval("13T10:00", "13T10:30")))


def test_scheduled_maintenance_makes_the_resource_unavailable(client: TestClient) -> None:
    assert SEM not in ids(search(client, interval("21T09:00", "21T10:00")))


def test_ended_maintenance_blocks_only_until_it_ended(client: TestClient) -> None:
    assert SEM not in ids(search(client, interval("03T15:00", "03T16:00")))
    assert SEM in ids(search(client, interval("03T17:00", "03T18:00")))


def test_interval_touching_a_reservation_is_free(client: TestClient) -> None:
    assert SEM in ids(search(client, interval("12T08:00", "12T10:00")))
    assert SEM in ids(search(client, interval("12T12:00", "12T13:00")))


def test_cancelled_and_rejected_reservations_do_not_block(client: TestClient) -> None:
    assert TEM in ids(search(client, interval("14T14:00", "14T16:00")))
    assert ROOM in ids(search(client, interval("06T12:00", "06T13:00")))


def test_reservation_created_later_blocks_the_interval(
    client: TestClient, db_session: Session
) -> None:
    db_session.execute(
        text("UPDATE reservations SET status = 'CONFIRMED' WHERE id = 1045"),
    )

    assert TEM not in ids(search(client, interval("14T15:00", "14T17:00")))


def test_only_active_catalog_resources_are_listed(client: TestClient, db_session: Session) -> None:
    db_session.execute(
        text("UPDATE resources SET status = 'FAULTY' WHERE id = :id"), {"id": RAMAN}
    )
    db_session.execute(
        text("UPDATE resources SET deleted_at = now() WHERE id = :id"), {"id": ROOM}
    )

    found = ids(search(client, interval("16T10:00", "16T11:00")))

    assert RAMAN not in found
    assert ROOM not in found
    assert SEM in found


def test_catalog_filters_and_page_count_apply(client: TestClient) -> None:
    all_free = search(client, interval("12T11:00", "12T13:00", size=100))
    rooms = search(client, interval("12T11:00", "12T13:00", categoryId=3))
    first = search(client, interval("12T11:00", "12T13:00", size=1))

    assert ids(rooms) == {ROOM}
    assert all_free["page"]["totalElements"] == len(all_free["content"])
    assert first["page"]["totalElements"] == all_free["page"]["totalElements"]
    assert len(first["content"]) == 1


def test_text_and_tag_filters_apply(client: TestClient) -> None:
    by_text = search(client, interval("16T10:00", "16T11:00", q="Raman"))
    by_tag = search(client, interval("16T10:00", "16T11:00", tag="sală"))

    assert ids(by_text) == {RAMAN}
    assert ids(by_tag) == {ROOM}


def test_user_certified_is_shown_for_the_current_user(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)
    body = search(client, interval("16T10:00", "16T11:00"))

    certified = {item["id"]: item["userCertified"] for item in body["content"]}
    assert certified[SEM] is True
    assert certified[ROOM] is False


def test_end_must_be_after_start(client: TestClient) -> None:
    assert_validation_error(client.get(URL, params=interval("12T11:00", "12T11:00")), "end")
    assert_validation_error(client.get(URL, params=interval("12T11:00", "12T10:00")), "end")


def test_interval_is_required_and_must_have_a_time_zone(client: TestClient) -> None:
    response = client.get(URL, params={"end": "2026-11-12T11:00:00+02:00"})
    assert response.status_code == 400, response.text

    response = client.get(URL, params={"start": "2026-11-12T10:00", "end": "2026-11-12T11:00"})
    assert response.status_code == 400, response.text


def test_requires_authentication(real_auth: TestClient) -> None:
    response = real_auth.get(URL, params=interval("12T11:00", "12T13:00"))

    assert response.status_code == 401
