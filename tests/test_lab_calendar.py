from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

# Săptămâna 9-13 noiembrie 2026 din datele de test (db/seed.sql), ca în tichet.
WEEK = {"from": "2026-11-09T00:00:00+02:00", "to": "2026-11-14T00:00:00+02:00"}
CORP_C = ["Microscop electronic SEM", "Microscop electronic TEM", "Sala de seminar C105",
          "Spectrometru Raman"]  # fmt: skip
SEM_ID = 7
TEM_ID = 9


def lab(client: TestClient, **params: Any) -> Any:
    return client.get("/api/calendar", params={"location": "Corp C", **WEEK, **params})


def names(response: Any) -> list[str]:
    return [item["resource"]["name"] for item in response.json()["resources"]]


def test_lab_calendar_shows_every_resource_of_the_location(client: TestClient) -> None:
    response = lab(client)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["location"] == "Corp C"
    assert body["start"] == "2026-11-09T00:00:00+02:00"
    assert names(response) == CORP_C


def test_each_resource_has_the_same_calendar_as_its_own_endpoint(client: TestClient) -> None:
    consolidated = {item["resource"]["id"]: item for item in lab(client).json()["resources"]}

    single = client.get(
        f"/api/resources/{SEM_ID}/calendar",
        params={"start": WEEK["from"], "end": WEEK["to"]},
    ).json()

    assert consolidated[SEM_ID] == single
    # Cererea SEM din 12 noiembrie (1042) ocupă calendarul.
    assert any(entry["type"] == "PENDING" for entry in consolidated[SEM_ID]["entries"])


def test_location_matches_the_beginning_without_case(client: TestClient) -> None:
    assert names(lab(client, location="corp c")) == CORP_C
    assert names(lab(client, location="Corp C, sala C2")) == [
        "Microscop electronic SEM",
        "Microscop electronic TEM",
        "Spectrometru Raman",
    ]


def test_category_filter_keeps_only_that_category(client: TestClient) -> None:
    response = lab(client, categoryId=1)

    assert names(response) == ["Microscop electronic SEM", "Microscop electronic TEM"]


def test_faulty_resource_is_missing(client: TestClient, db_session: Session) -> None:
    db_session.execute(
        text("UPDATE resources SET status = 'FAULTY' WHERE id = :id"), {"id": TEM_ID}
    )

    assert "Microscop electronic TEM" not in names(lab(client))


def test_deleted_resource_is_missing(client: TestClient, db_session: Session) -> None:
    db_session.execute(
        text("UPDATE resources SET deleted_at = now() WHERE id = :id"), {"id": SEM_ID}
    )

    assert "Microscop electronic SEM" not in names(lab(client))


def test_location_without_resources_returns_an_empty_list(client: TestClient) -> None:
    response = lab(client, location="Corp Z")

    assert response.status_code == 200
    assert response.json()["resources"] == []


def test_wildcards_in_location_are_plain_text(client: TestClient) -> None:
    assert lab(client, location="%").json()["resources"] == []
    assert lab(client, location="Corp _").json()["resources"] == []


def test_interval_longer_than_the_setting_returns_400(client: TestClient) -> None:
    response = lab(client, **{"to": "2026-12-31T00:00:00+02:00"})

    assert response.status_code == 400
    assert response.json()["errors"][0] == {
        "field": "end",
        "message": "Intervalul poate avea cel mult 31 de zile.",
    }


def test_end_before_start_returns_400(client: TestClient) -> None:
    response = lab(client, **{"to": "2026-11-08T00:00:00+02:00"})

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "end"


@pytest.mark.parametrize("location", [None, "", "   "])
def test_missing_location_returns_400(client: TestClient, location: str | None) -> None:
    params: dict[str, Any] = dict(WEEK)
    if location is not None:
        params["location"] = location

    response = client.get("/api/calendar", params=params)

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "location"


def test_lab_calendar_requires_authentication(real_auth: TestClient) -> None:
    assert real_auth.get("/api/calendar", params={"location": "Corp C", **WEEK}).status_code == 401
