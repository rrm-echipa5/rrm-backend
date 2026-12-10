from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.modules.reservations.jobs import send_due_reminders

COORDINATOR_ANDREI = 2
STUDENT_ANA = 3
RAMAN_ID = 12
PROJECT_NANO = 1
MINUTE = timedelta(minutes=1)

INSERT_RESERVATION = text(
    """
    INSERT INTO reservations (resource_id, requester_id, project_id, start_at, end_at, purpose,
                              status, approval_flow, check_in_deadline, created_at, cancelled_at)
    VALUES (:resource_id, :requester_id, :project_id, :start, :start + interval '1 hour',
            'Test de reminder', :status, 'COORDINATOR', :start + interval '15 minutes',
            :created_at, CASE WHEN :status = 'CANCELLED' THEN :created_at END)
    RETURNING id
    """
)


def database_now(db_session: Session) -> datetime:
    value = db_session.scalar(text("SELECT now()"))
    assert isinstance(value, datetime)
    return value


def add_reservation(
    db_session: Session, start: datetime, created_at: datetime, status: str = "CONFIRMED"
) -> int:
    reservation_id = db_session.scalar(
        INSERT_RESERVATION,
        {
            "resource_id": RAMAN_ID,
            "requester_id": STUDENT_ANA,
            "project_id": PROJECT_NANO,
            "start": start,
            "status": status,
            "created_at": created_at,
        },
    )
    assert reservation_id is not None
    db_session.commit()
    return int(reservation_id)


def reminders(db_session: Session, reservation_id: int, channel: str = "IN_APP") -> list[str]:
    query = text(
        """
        SELECT body FROM notifications
        WHERE reservation_id = :id AND type = 'RESERVATION_REMINDER' AND channel = :channel
          AND recipient_id = :recipient
        """
    )
    params = {"id": reservation_id, "channel": channel, "recipient": STUDENT_ANA}
    return list(db_session.scalars(query, params))


def test_confirmed_reservation_gets_both_reminders_once(db_session: Session) -> None:
    now = database_now(db_session)
    start = now + timedelta(hours=30)
    reservation_id = add_reservation(db_session, start, now - timedelta(days=2))

    send_due_reminders(db_session, start - timedelta(hours=24) + MINUTE)
    send_due_reminders(db_session, start - timedelta(hours=24) + 2 * MINUTE)
    assert len(reminders(db_session, reservation_id)) == 1

    send_due_reminders(db_session, start - timedelta(hours=1) + MINUTE)
    send_due_reminders(db_session, start - timedelta(hours=1) + 2 * MINUTE)
    assert len(reminders(db_session, reservation_id)) == 2
    assert len(reminders(db_session, reservation_id, "EMAIL")) == 2
    assert all(
        body.startswith("Rezervarea ta pentru Spectrometru Raman începe pe ")
        for body in reminders(db_session, reservation_id)
    )


def test_reservation_confirmed_less_than_24_hours_before_gets_only_the_1_hour_reminder(
    db_session: Session,
) -> None:
    now = database_now(db_session)
    start = now + timedelta(hours=3)
    reservation_id = add_reservation(db_session, start, now)

    send_due_reminders(db_session, now + MINUTE)
    assert reminders(db_session, reservation_id) == []

    send_due_reminders(db_session, start - timedelta(hours=1) + MINUTE)
    assert len(reminders(db_session, reservation_id)) == 1


def test_reservation_confirmed_less_than_an_hour_before_gets_no_reminder(
    db_session: Session,
) -> None:
    now = database_now(db_session)
    reservation_id = add_reservation(db_session, now + timedelta(minutes=50), now)
    send_due_reminders(db_session, now + MINUTE)
    assert reminders(db_session, reservation_id) == []


def test_confirmation_moment_is_the_last_approval(db_session: Session) -> None:
    now = database_now(db_session)
    start = now + timedelta(hours=3)
    reservation_id = add_reservation(db_session, start, now - timedelta(days=2))
    db_session.execute(
        text(
            """
            INSERT INTO approvals (reservation_id, stage, decision, approver_id, decided_at)
            VALUES (:id, 'COORDINATOR', 'APPROVED', :approver, :decided_at)
            """
        ),
        {"id": reservation_id, "approver": COORDINATOR_ANDREI, "decided_at": now},
    )
    db_session.commit()
    send_due_reminders(db_session, now + MINUTE)
    assert reminders(db_session, reservation_id) == []


def test_cancelled_reservation_gets_no_reminder(db_session: Session) -> None:
    now = database_now(db_session)
    start = now + timedelta(hours=30)
    reservation_id = add_reservation(db_session, start, now - timedelta(days=2), "CANCELLED")
    send_due_reminders(db_session, start - timedelta(hours=24) + MINUTE)
    send_due_reminders(db_session, start - timedelta(hours=1) + MINUTE)
    assert reminders(db_session, reservation_id) == []


def test_job_stopped_over_both_moments_sends_a_single_reminder(db_session: Session) -> None:
    now = database_now(db_session)
    start = now + timedelta(hours=30)
    reservation_id = add_reservation(db_session, start, now - timedelta(days=2))
    send_due_reminders(db_session, start - timedelta(minutes=30))
    send_due_reminders(db_session, start - timedelta(minutes=29))
    assert len(reminders(db_session, reservation_id)) == 1


def test_reminders_follow_the_hours_before_setting(db_session: Session) -> None:
    now = database_now(db_session)
    start = now + timedelta(hours=30)
    reservation_id = add_reservation(db_session, start, now - timedelta(days=2))
    db_session.execute(
        text("UPDATE app_settings SET value = '[2]' WHERE key = 'reminders.hoursBefore'")
    )
    db_session.commit()

    send_due_reminders(db_session, start - timedelta(hours=24) + MINUTE)
    assert reminders(db_session, reservation_id) == []
    send_due_reminders(db_session, start - timedelta(hours=2) + MINUTE)
    send_due_reminders(db_session, start - timedelta(hours=1) + MINUTE)
    assert len(reminders(db_session, reservation_id)) == 1
