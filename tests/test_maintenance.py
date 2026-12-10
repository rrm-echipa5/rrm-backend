from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.modules.maintenance.models import MaintenanceBlock
from app.modules.maintenance.scheduler import apply_due_transitions
from app.modules.notifications.models import Notification

# Datele de test (db/seed.sql).
SYSTEM_ADMIN_ELENA = 1
COORDINATOR_ANDREI = 2  # coordonează echipa 1 (proiectele 1 și 2)
STUDENT_ANA = 3
ADMIN_MIHAI = 4  # utilizatorul implicit; administrează SEM, TEM și Raman
STUDENT_IOANA = 5
ADMIN_VLAD = 7
RAMAN_ID = 12
HPC_ID = 10  # administrată de Vlad
PROJECT_ZNO = 2  # echipa 1
UNKNOWN_ID = 999_999
SEED_BLOCKS = (30, 31)

BASE = f"/api/resources/{RAMAN_ID}/maintenance"
DAY = "2027-03-10"


def at(time: str, day: str = DAY) -> str:
    return f"{day}T{time}:00+02:00"


def body(**overrides: Any) -> dict[str, Any]:
    request = {
        "workType": "CALIBRATION",
        "start": at("08:00"),
        "end": at("18:00"),
        "reason": "Calibrarea laserului de 532 nm.",
    }
    return request | overrides


def add_reservation(
    db_session: Session,
    start: str,
    end: str,
    status: str = "CONFIRMED",
    requester_id: int = STUDENT_ANA,
    resource_id: int = RAMAN_ID,
) -> int:
    reservation_id = db_session.scalar(
        text(
            """
            INSERT INTO reservations (resource_id, requester_id, project_id, start_at, end_at,
                                      purpose, status, approval_flow, check_in_deadline,
                                      check_in_at, check_in_method)
            VALUES (:resource_id, :requester_id, :project_id, :start, :end, 'Spectre de test',
                    :status, 'COORDINATOR',
                    CAST(:start AS timestamptz) + interval '1 minute',
                    CASE WHEN :status = 'IN_PROGRESS' THEN CAST(:start AS timestamptz) END,
                    CASE WHEN :status = 'IN_PROGRESS' THEN 'WEB' END)
            RETURNING id
            """
        ),
        {
            "resource_id": resource_id,
            "requester_id": requester_id,
            "project_id": PROJECT_ZNO,
            "start": start,
            "end": end,
            "status": status,
        },
    )
    return int(reservation_id or 0)


def reservation(db_session: Session, reservation_id: int) -> dict[str, Any]:
    row = (
        db_session.execute(
            text("SELECT status, maintenance_id, cancel_reason FROM reservations WHERE id = :id"),
            {"id": reservation_id},
        )
        .mappings()
        .one()
    )
    return dict(row)


def resource_status(db_session: Session, resource_id: int = RAMAN_ID) -> str:
    return str(
        db_session.scalar(text("SELECT status FROM resources WHERE id = :id"), {"id": resource_id})
    )


def remaining_hours(db_session: Session) -> Decimal:
    return Decimal(
        db_session.scalar(
            text("SELECT remaining_hours FROM project_budgets WHERE id = :id"),
            {"id": PROJECT_ZNO},
        )
        or 0
    )


def notices(db_session: Session, user_id: int, channel: str = "IN_APP") -> list[Notification]:
    return list(
        db_session.scalars(
            select(Notification).where(
                Notification.recipient_id == user_id,
                Notification.channel == channel,
                # Blocările 30 și 31 din datele de test au deja notificările lor.
                Notification.maintenance_id.not_in(SEED_BLOCKS),
            )
        ).all()
    )


def iso(moment: datetime) -> str:
    return moment.isoformat()


# --- KAN-95: previzualizarea -------------------------------------------------------------


def test_preview_of_a_free_interval_has_nothing_affected(client: TestClient) -> None:
    response = client.post(f"{BASE}/preview", json=body())

    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["resource"] == {"id": RAMAN_ID, "name": "Spectrometru Raman"}
    assert preview["affectedReservations"] == []
    assert preview["inProgressReservation"] is None
    assert preview["totalHoursReturned"] == 0


def test_preview_lists_affected_reservations_without_saving(
    client: TestClient, db_session: Session
) -> None:
    confirmed = add_reservation(db_session, at("09:00"), at("11:00"))
    pending = add_reservation(db_session, at("13:00"), at("14:00"), "PENDING", STUDENT_IOANA)
    add_reservation(db_session, at("18:00"), at("19:00"))  # după interval

    response = client.post(f"{BASE}/preview", json=body())

    assert response.status_code == 200, response.text
    affected = response.json()["affectedReservations"]
    assert [(item["id"], item["status"], item["hoursReturned"]) for item in affected] == [
        (confirmed, "CONFIRMED", 2.0),
        (pending, "PENDING", 0.0),
    ]
    assert affected[0]["coordinator"] == {
        "id": COORDINATOR_ANDREI,
        "name": "Andrei Rusu",
        "email": None,
    }
    assert affected[0]["project"] == {"id": PROJECT_ZNO, "title": "Filme subțiri de ZnO"}
    assert response.json()["totalHoursReturned"] == 2.0
    assert reservation(db_session, confirmed)["status"] == "CONFIRMED"
    assert (
        db_session.scalar(select(MaintenanceBlock).where(MaintenanceBlock.resource_id == RAMAN_ID))
        is None
    )


def test_preview_without_end_affects_all_future_reservations(
    client: TestClient, db_session: Session
) -> None:
    later = add_reservation(db_session, "2027-06-01T09:00:00+03:00", "2027-06-01T10:00:00+03:00")

    response = client.post(f"{BASE}/preview", json=body(end=None))

    assert response.status_code == 200, response.text
    assert response.json()["end"] is None
    assert [item["id"] for item in response.json()["affectedReservations"]] == [later]


def test_preview_shows_the_session_in_progress_separately(
    client: TestClient, db_session: Session
) -> None:
    now = datetime.now(UTC)
    session_id = add_reservation(
        db_session, iso(now - timedelta(minutes=30)), iso(now + timedelta(hours=1)), "IN_PROGRESS"
    )

    response = client.post(
        f"{BASE}/preview", json=body(start=iso(now), end=iso(now + timedelta(hours=4)))
    )

    assert response.status_code == 200, response.text
    assert response.json()["inProgressReservation"]["id"] == session_id
    assert response.json()["affectedReservations"] == []


def test_preview_with_end_before_start_returns_400(client: TestClient) -> None:
    response = client.post(f"{BASE}/preview", json=body(end=at("07:00")))

    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "end"


def test_preview_in_the_past_returns_422(client: TestClient) -> None:
    response = client.post(
        f"{BASE}/preview",
        json=body(start=at("08:00", "2026-01-05"), end=at("10:00", "2026-01-05")),
    )

    assert response.status_code == 422
    assert response.json()["code"] == "INTERVAL_IN_PAST"


def test_preview_overlapping_a_scheduled_block_returns_409_with_it(
    client: TestClient, db_session: Session
) -> None:
    existing_id = db_session.scalar(
        text(
            """
            INSERT INTO maintenance_blocks (resource_id, work_type, start_at, end_at, reason,
                                            created_by)
            VALUES (:resource_id, 'MAINTENANCE', :start, :end, 'Curățarea opticii.', 4)
            RETURNING id
            """
        ),
        {"resource_id": RAMAN_ID, "start": at("08:00"), "end": at("18:00")},
    )

    response = client.post(f"{BASE}/preview", json=body(start=at("17:00"), end=at("20:00")))

    assert response.status_code == 409
    assert response.json()["code"] == "MAINTENANCE_OVERLAP"
    assert response.json()["existingMaintenance"]["id"] == existing_id
    assert response.json()["existingMaintenance"]["reason"] == "Curățarea opticii."


@pytest.mark.parametrize(
    "missing", [{"workType": None}, {"reason": "ab"}, {"start": "10.03.2027 08:00"}]
)
def test_preview_with_invalid_body_returns_400(
    client: TestClient, missing: dict[str, Any]
) -> None:
    assert client.post(f"{BASE}/preview", json=body(**missing)).status_code == 400


def test_only_the_resource_administrator_can_block_it(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    assert (
        client.post(f"/api/resources/{HPC_ID}/maintenance/preview", json=body()).status_code == 403
    )
    as_user(SYSTEM_ADMIN_ELENA)
    assert client.post(f"{BASE}/preview", json=body()).status_code == 403
    as_user(STUDENT_ANA)
    assert client.post(f"{BASE}/preview", json=body()).status_code == 403


def test_unknown_resource_returns_404(client: TestClient) -> None:
    response = client.post(f"/api/resources/{UNKNOWN_ID}/maintenance/preview", json=body())

    assert response.status_code == 404


# --- KAN-96: blocarea --------------------------------------------------------------------


def test_block_without_affected_reservations_is_scheduled(
    client: TestClient, db_session: Session
) -> None:
    response = client.post(BASE, json=body())

    assert response.status_code == 201, response.text
    result = response.json()
    assert result["maintenance"]["status"] == "SCHEDULED"
    assert result["maintenance"]["workType"] == "CALIBRATION"
    assert result["maintenance"]["createdBy"]["id"] == ADMIN_MIHAI
    assert result["cancelledReservations"] == []
    assert result["notificationsQueued"] == 0
    assert response.headers["Location"].endswith(f"{BASE}/{result['maintenance']['id']}")
    assert resource_status(db_session) == "ACTIVE"


def test_block_cancels_reservations_returns_hours_and_notifies(
    client: TestClient, db_session: Session
) -> None:
    confirmed = add_reservation(db_session, at("09:00"), at("11:00"))
    pending = add_reservation(db_session, at("13:00"), at("14:00"), "PENDING", STUDENT_IOANA)
    before = remaining_hours(db_session)

    response = client.post(BASE, json=body())

    assert response.status_code == 201, response.text
    result = response.json()
    block_id = result["maintenance"]["id"]
    assert [item["id"] for item in result["cancelledReservations"]] == [confirmed, pending]
    for reservation_id in (confirmed, pending):
        row = reservation(db_session, reservation_id)
        assert row["status"] == "CANCELLED"
        assert row["maintenance_id"] == block_id
        assert row["cancel_reason"] == "Mentenanță: Calibrarea laserului de 532 nm."
    assert remaining_hours(db_session) == before + 2
    # Ana, Ioana și coordonatorul lor, Andrei (o dată pentru fiecare rezervare).
    assert result["notificationsQueued"] == 4
    ana = notices(db_session, STUDENT_ANA)
    assert len(ana) == 1
    assert "Calibrarea laserului" in ana[0].body
    assert "Intervale libere propuse" in ana[0].body
    assert len(notices(db_session, COORDINATOR_ANDREI)) == 2
    assert len(notices(db_session, STUDENT_ANA, "EMAIL")) == 1


def test_block_without_email_sends_only_in_app_notices(
    client: TestClient, db_session: Session
) -> None:
    add_reservation(db_session, at("09:00"), at("11:00"))

    client.post(BASE, json=body(notifyByEmail=False))

    assert len(notices(db_session, STUDENT_ANA)) == 1
    assert notices(db_session, STUDENT_ANA, "EMAIL") == []


def test_failing_email_does_not_undo_the_block(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    class BrokenSmtp:
        def send(self, to: str, subject: str, body: str) -> None:
            raise OSError("Serverul SMTP nu răspunde.")

    monkeypatch.setattr("app.modules.notifications.outbox.get_email_sender", BrokenSmtp)
    reservation_id = add_reservation(db_session, at("09:00"), at("11:00"))

    response = client.post(BASE, json=body())

    assert response.status_code == 201, response.text
    assert reservation(db_session, reservation_id)["status"] == "CANCELLED"
    email = notices(db_session, STUDENT_ANA, "EMAIL")[0]
    assert email.sent_at is None


def test_block_starting_now_is_active_and_puts_the_resource_in_maintenance(
    client: TestClient, db_session: Session
) -> None:
    now = datetime.now(UTC)

    response = client.post(BASE, json=body(start=iso(now), end=iso(now + timedelta(hours=2))))

    assert response.status_code == 201, response.text
    assert response.json()["maintenance"]["status"] == "ACTIVE"
    assert resource_status(db_session) == "MAINTENANCE"


def test_block_without_end_starting_now_marks_the_resource_faulty(
    client: TestClient, db_session: Session
) -> None:
    response = client.post(BASE, json=body(start=iso(datetime.now(UTC)), end=None))

    assert response.status_code == 201, response.text
    assert resource_status(db_session) == "FAULTY"


def test_session_in_progress_needs_a_choice(client: TestClient, db_session: Session) -> None:
    now = datetime.now(UTC)
    add_reservation(
        db_session, iso(now - timedelta(minutes=30)), iso(now + timedelta(hours=1)), "IN_PROGRESS"
    )

    response = client.post(BASE, json=body(start=iso(now), end=iso(now + timedelta(hours=4))))

    assert response.status_code == 422
    assert response.json()["code"] == "SESSION_IN_PROGRESS"


def test_postpone_start_moves_the_block_after_the_session(
    client: TestClient, db_session: Session
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    session_end = now + timedelta(hours=1)
    session_id = add_reservation(
        db_session, iso(now - timedelta(minutes=30)), iso(session_end), "IN_PROGRESS"
    )

    response = client.post(
        BASE,
        json=body(
            start=iso(now), end=iso(now + timedelta(hours=4)), inProgressHandling="POSTPONE_START"
        ),
    )

    assert response.status_code == 201, response.text
    block = response.json()["maintenance"]
    assert datetime.fromisoformat(block["start"]) == session_end
    assert block["status"] == "SCHEDULED"
    assert reservation(db_session, session_id)["status"] == "IN_PROGRESS"


def test_interrupt_ends_the_session_and_notifies_the_user(
    client: TestClient, db_session: Session
) -> None:
    now = datetime.now(UTC)
    session_id = add_reservation(
        db_session, iso(now - timedelta(minutes=30)), iso(now + timedelta(hours=1)), "IN_PROGRESS"
    )

    response = client.post(
        BASE,
        json=body(
            start=iso(now), end=iso(now + timedelta(hours=4)), inProgressHandling="INTERRUPT"
        ),
    )

    assert response.status_code == 201, response.text
    assert reservation(db_session, session_id)["status"] == "COMPLETED"
    assert response.json()["maintenance"]["status"] == "ACTIVE"
    assert [notice.title for notice in notices(db_session, STUDENT_ANA)] == [
        "Sesiune întreruptă: Spectrometru Raman"
    ]


def test_student_cannot_block_a_resource(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    as_user(STUDENT_ANA)

    assert client.post(BASE, json=body()).status_code == 403


def test_block_overlapping_another_returns_409(client: TestClient) -> None:
    client.post(BASE, json=body())

    response = client.post(BASE, json=body(start=at("12:00"), end=at("20:00")))

    assert response.status_code == 409
    assert response.json()["code"] == "MAINTENANCE_OVERLAP"


def test_new_reservation_cannot_overlap_the_block(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    client.post(BASE, json=body())
    as_user(STUDENT_ANA)

    response = client.post(
        "/api/reservations",
        json={
            "resourceId": RAMAN_ID,
            "projectId": PROJECT_ZNO,
            "start": at("10:00"),
            "end": at("11:00"),
            "purpose": "Spectre Raman pentru filmele de ZnO.",
        },
    )

    assert response.status_code == 409


# --- KAN-97: citirea, modificarea, încheierea, anularea și Scheduler-ul --------------------


def create(client: TestClient, **overrides: Any) -> dict[str, Any]:
    response = client.post(BASE, json=body(**overrides))
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()["maintenance"]
    return result


def test_get_returns_the_block_with_cancelled_reservations(
    client: TestClient, db_session: Session, as_user: Callable[[int], None]
) -> None:
    reservation_id = add_reservation(db_session, at("09:00"), at("11:00"))
    block = create(client)
    as_user(SYSTEM_ADMIN_ELENA)

    response = client.get(f"{BASE}/{block['id']}")

    assert response.status_code == 200, response.text
    assert [item["id"] for item in response.json()["cancelledReservations"]] == [reservation_id]
    assert response.json()["maintenance"]["cancelledReservationsCount"] == 1


def test_history_hides_reason_and_count_from_other_users(
    client: TestClient, as_user: Callable[[int], None]
) -> None:
    create(client)

    as_admin = client.get(BASE).json()["content"]
    as_user(STUDENT_ANA)
    as_student = client.get(BASE).json()["content"]

    assert as_admin[0]["reason"] == "Calibrarea laserului de 532 nm."
    assert as_admin[0]["cancelledReservationsCount"] == 0
    assert as_student[0]["reason"] is None
    assert as_student[0]["cancelledReservationsCount"] is None
    assert client.get(f"{BASE}/{as_admin[0]['id']}").status_code == 403


def test_history_filters_by_status(client: TestClient) -> None:
    create(client)

    scheduled = client.get(BASE, params={"status": "SCHEDULED"}).json()
    ended = client.get(BASE, params={"status": "CANCELLED"}).json()

    assert scheduled["page"]["totalElements"] == 1
    assert ended["page"]["totalElements"] == 0


def test_extending_cancels_reservations_in_the_new_part(
    client: TestClient, db_session: Session
) -> None:
    block = create(client)
    later = add_reservation(db_session, at("19:00"), at("20:00"))

    response = client.put(f"{BASE}/{block['id']}", json=body(end=at("21:00")))

    assert response.status_code == 200, response.text
    assert [item["id"] for item in response.json()["cancelledReservations"]] == [later]
    assert reservation(db_session, later)["status"] == "CANCELLED"


def test_shortening_frees_the_interval_and_tells_the_affected_users(
    client: TestClient, db_session: Session
) -> None:
    reservation_id = add_reservation(db_session, at("15:00"), at("16:00"))
    block = create(client)

    response = client.put(f"{BASE}/{block['id']}", json=body(end=at("12:00")))

    assert response.status_code == 200, response.text
    assert reservation(db_session, reservation_id)["status"] == "CANCELLED"
    titles = [notice.title for notice in notices(db_session, STUDENT_ANA)]
    assert "Interval eliberat: Spectrometru Raman" in titles


def test_a_freed_interval_is_announced_only_once(client: TestClient, db_session: Session) -> None:
    add_reservation(db_session, at("15:00"), at("16:00"))
    block = create(client)
    client.put(f"{BASE}/{block['id']}", json=body(end=at("12:00")))
    before = len(notices(db_session, STUDENT_ANA))

    response = client.put(
        f"{BASE}/{block['id']}", json=body(end=at("12:00"), reason="Alt motiv, același interval.")
    )

    assert response.status_code == 200, response.text
    assert response.json()["notificationsQueued"] == 0
    assert len(notices(db_session, STUDENT_ANA)) == before


def test_cancelling_a_scheduled_block_frees_it(client: TestClient, db_session: Session) -> None:
    add_reservation(db_session, at("09:00"), at("11:00"))
    block = create(client)

    response = client.post(f"{BASE}/{block['id']}/cancel")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "CANCELLED"
    titles = [notice.title for notice in notices(db_session, STUDENT_ANA)]
    assert "Interval eliberat: Spectrometru Raman" in titles
    assert client.post(f"{BASE}/preview", json=body()).status_code == 200


def test_ending_early_reactivates_the_resource(client: TestClient, db_session: Session) -> None:
    now = datetime.now(UTC)
    block = create(client, start=iso(now), end=iso(now + timedelta(hours=3)))

    response = client.post(f"{BASE}/{block['id']}/end")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "ENDED"
    assert response.json()["endedAt"] is not None
    # Restul intervalului planificat redevine liber.
    assert datetime.fromisoformat(response.json()["end"]) < now + timedelta(hours=1)
    assert resource_status(db_session) == "ACTIVE"


def test_indefinite_block_is_reactivated_with_end(client: TestClient, db_session: Session) -> None:
    block = create(client, start=iso(datetime.now(UTC)), end=None)
    assert resource_status(db_session) == "FAULTY"

    response = client.post(f"{BASE}/{block['id']}/end")

    assert response.status_code == 200, response.text
    assert resource_status(db_session) == "ACTIVE"


def test_ended_or_cancelled_blocks_cannot_change(client: TestClient) -> None:
    block = create(client)
    client.post(f"{BASE}/{block['id']}/cancel")

    assert client.put(f"{BASE}/{block['id']}", json=body()).status_code == 409
    assert client.post(f"{BASE}/{block['id']}/cancel").status_code == 409
    assert client.post(f"{BASE}/{block['id']}/end").status_code == 409


def test_start_of_an_active_block_cannot_change(client: TestClient) -> None:
    now = datetime.now(UTC)
    block = create(client, start=iso(now), end=iso(now + timedelta(hours=3)))

    response = client.put(
        f"{BASE}/{block['id']}",
        json=body(start=iso(now + timedelta(hours=1)), end=iso(now + timedelta(hours=3))),
    )

    assert response.status_code == 409
    assert response.json()["code"] == "INVALID_STATE"


def test_active_block_can_only_be_ended_not_cancelled(client: TestClient) -> None:
    now = datetime.now(UTC)
    block = create(client, start=iso(now), end=iso(now + timedelta(hours=3)))

    assert client.post(f"{BASE}/{block['id']}/cancel").status_code == 409


def test_unknown_block_returns_404(client: TestClient) -> None:
    assert client.get(f"{BASE}/{UNKNOWN_ID}").status_code == 404
    assert client.post(f"{BASE}/{UNKNOWN_ID}/end").status_code == 404


def test_scheduler_starts_and_ends_blocks_on_time(client: TestClient, db_session: Session) -> None:
    block = create(client)
    start = datetime.fromisoformat(block["start"])
    end = datetime.fromisoformat(block["end"])

    apply_due_transitions(db_session, start + timedelta(minutes=1))
    db_session.expire_all()
    assert db_session.get(MaintenanceBlock, block["id"]).status == "ACTIVE"  # type: ignore[union-attr]
    assert resource_status(db_session) == "MAINTENANCE"

    apply_due_transitions(db_session, end + timedelta(minutes=1))
    db_session.expire_all()
    ended = db_session.get(MaintenanceBlock, block["id"])
    assert ended is not None
    assert ended.status == "ENDED"
    assert ended.ended_at == end
    assert resource_status(db_session) == "ACTIVE"


def test_scheduler_ends_a_scheduled_block_whose_interval_has_passed(
    db_session: Session,
) -> None:
    # Calibrarea SEM 31 din datele de test (20-21 noiembrie 2026) a rămas programată.
    apply_due_transitions(db_session, datetime(2026, 12, 1, tzinfo=UTC))

    block = db_session.get(MaintenanceBlock, 31)
    assert block is not None
    assert block.status == "ENDED"
    assert resource_status(db_session, 7) == "ACTIVE"


def test_scheduler_keeps_an_indefinite_block_until_end(
    client: TestClient, db_session: Session
) -> None:
    block = create(client, end=None)

    apply_due_transitions(db_session, datetime(2030, 1, 1, tzinfo=UTC))

    db_session.expire_all()
    assert db_session.get(MaintenanceBlock, block["id"]).status == "ACTIVE"  # type: ignore[union-attr]
    assert resource_status(db_session) == "FAULTY"


def test_maintenance_requires_authentication(real_auth: TestClient) -> None:
    assert real_auth.get(BASE).status_code == 401
