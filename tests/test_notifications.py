import asyncio
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Any

import aiosmtplib
import pytest
from aiosmtplib import SMTPException
from fastapi import BackgroundTasks
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.notifications import outbox
from app.modules.notifications import service as service_module
from app.modules.notifications.email import SmtpEmailSender
from app.modules.notifications.models import Notification, NotificationChannel, NotificationType
from app.modules.notifications.outbox import deliver_after_commit, deliver_emails
from app.modules.notifications.service import NotificationService
from app.modules.users.models import User

COORDINATOR_ANDREI = 2
RESERVATION_1048 = 1048


# Titlul e-mailului din teste; datele de test au și ele e-mailuri netrimise, pe care jobul de
# reîncercare le trimite odată cu el.
TITLE = "Cerere nouă: Spectrometru Raman"


class FakeSmtp:
    """Serverul SMTP simulat: reține mesajele și refuză primele `failures` trimiteri ale
    e-mailului din teste."""

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.sent: list[tuple[str, str, str]] = []

    def send(self, to: str, subject: str, body: str) -> None:
        if subject == TITLE and self.failures > 0:
            self.failures -= 1
            raise SMTPException("421 Service not available")
        self.sent.append((to, subject, body))

    def sent_to_tests(self) -> list[tuple[str, str, str]]:
        return [message for message in self.sent if message[1] == TITLE]


def notify_andrei(session: Session, *, email: bool = True) -> Notification:
    service = NotificationService(session)
    service.notify(
        COORDINATOR_ANDREI,
        NotificationType.APPROVAL_REQUIRED,
        TITLE,
        "Ioana Dumitru a cerut Spectrometru Raman pe 11.11.2026, 14:00-15:30.",
        reservation_id=RESERVATION_1048,
        email=email,
    )
    session.commit()
    return email_row(session)


def email_row(session: Session) -> Notification:
    row = session.scalars(
        select(Notification)
        .where(
            Notification.recipient_id == COORDINATOR_ANDREI,
            Notification.channel == NotificationChannel.EMAIL,
        )
        .order_by(Notification.id.desc())
    ).first()
    assert row is not None
    return row


def rows_for(session: Session, title: str) -> list[Notification]:
    return list(session.scalars(select(Notification).where(Notification.title == title)))


def test_notify_saves_only_the_in_app_notification_without_email(db_session: Session) -> None:
    service = NotificationService(db_session)
    notification = service.notify(
        COORDINATOR_ANDREI, NotificationType.RESERVATION_REMINDER, "Reminder KAN-112", "Mâine."
    )
    db_session.commit()

    rows = rows_for(db_session, "Reminder KAN-112")
    assert [row.channel for row in rows] == [NotificationChannel.IN_APP]
    assert notification.id == rows[0].id
    assert rows[0].read_at is None


def test_notify_with_email_queues_the_email_after_the_response(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivered: list[list[int]] = []
    monkeypatch.setattr(service_module, "deliver_after_commit", delivered.append)
    tasks = BackgroundTasks()
    service = NotificationService(db_session, tasks)

    service.notify(
        COORDINATOR_ANDREI,
        NotificationType.APPROVAL_REQUIRED,
        "Cerere KAN-112",
        "Text.",
        reservation_id=RESERVATION_1048,
        email=True,
    )
    assert all(row.id is None for row in db_session.new)
    db_session.commit()

    rows = rows_for(db_session, "Cerere KAN-112")
    assert sorted(row.channel for row in rows) == [
        NotificationChannel.EMAIL,
        NotificationChannel.IN_APP,
    ]
    message = next(row for row in rows if row.channel == NotificationChannel.EMAIL)
    assert message.sent_at is None
    assert message.send_attempts == 0
    assert message.reservation_id == RESERVATION_1048
    assert len(tasks.tasks) == 1
    asyncio.run(tasks())
    assert delivered == [[message.id]]


def test_email_of_a_rolled_back_operation_is_not_sent(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivered: list[list[int]] = []
    monkeypatch.setattr(service_module, "deliver_after_commit", delivered.append)
    tasks = BackgroundTasks()
    NotificationService(db_session, tasks).notify(
        COORDINATOR_ANDREI, NotificationType.APPROVAL_REQUIRED, "Anulat", "Text.", email=True
    )
    db_session.flush()
    db_session.rollback()

    asyncio.run(tasks())

    assert delivered == []


def test_email_is_sent_to_the_recipient_address(db_session: Session) -> None:
    message = notify_andrei(db_session)
    smtp = FakeSmtp()

    sent = deliver_emails(db_session, smtp, notification_ids=[message.id])

    andrei = db_session.get(User, COORDINATOR_ANDREI)
    assert andrei is not None
    assert sent == 1
    assert smtp.sent == [(andrei.email, message.title, message.body)]
    assert message.sent_at is not None
    assert message.send_attempts == 1
    assert message.last_error is None


def test_failed_email_is_retried_after_the_configured_pauses(db_session: Session) -> None:
    message = notify_andrei(db_session)
    created = message.created_at
    smtp = FakeSmtp(failures=2)

    deliver_emails(db_session, smtp, notification_ids=[message.id])
    assert message.send_attempts == 1
    assert message.sent_at is None
    assert message.last_error == "SMTPException: 421 Service not available"

    deliver_emails(db_session, smtp, now=created + timedelta(minutes=4))
    assert message.send_attempts == 1

    deliver_emails(db_session, smtp, now=created + timedelta(minutes=5))
    assert message.send_attempts == 2
    assert message.sent_at is None

    deliver_emails(db_session, smtp, now=created + timedelta(minutes=19))
    assert message.send_attempts == 2

    deliver_emails(db_session, smtp, now=created + timedelta(minutes=20))
    assert message.send_attempts == 3
    assert message.sent_at == created + timedelta(minutes=20)
    assert message.last_error is None
    assert len(smtp.sent_to_tests()) == 1


def test_email_stays_unsent_after_the_last_attempt(db_session: Session) -> None:
    message = notify_andrei(db_session)
    created = message.created_at
    smtp = FakeSmtp(failures=10)

    for minutes in (0, 5, 20, 80, 1000):
        deliver_emails(db_session, smtp, now=created + timedelta(minutes=minutes))

    assert message.send_attempts == 4
    assert message.sent_at is None
    assert message.last_error == "SMTPException: 421 Service not available"
    assert smtp.failures == 6


def test_retry_pauses_come_from_the_global_setting(db_session: Session) -> None:
    db_session.execute(
        text("UPDATE app_settings SET value = '[1]' WHERE key = 'notifications.emailRetryMinutes'")
    )
    message = notify_andrei(db_session)
    created = message.created_at
    smtp = FakeSmtp(failures=10)

    for minutes in (0, 1, 60):
        deliver_emails(db_session, smtp, now=created + timedelta(minutes=minutes))

    assert message.send_attempts == 2


def test_invalid_retry_setting_falls_back_to_the_default_pauses(db_session: Session) -> None:
    db_session.execute(
        text(
            "UPDATE app_settings SET value = '[true]' "
            "WHERE key = 'notifications.emailRetryMinutes'"
        )
    )

    assert outbox.retry_minutes(db_session) == (5, 15, 60)


def test_smtp_sender_sends_a_single_line_subject(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[EmailMessage, dict[str, Any]]] = []

    async def fake_send(message: EmailMessage, **options: Any) -> None:
        calls.append((message, options))

    monkeypatch.setattr(aiosmtplib, "send", fake_send)
    settings = Settings(smtp_host="smtp.test", smtp_port=2525, smtp_username="rrm")

    SmtpEmailSender(settings).send("andrei.rusu@usv.ro", "Cerere nouă:\nMicroscop SEM", "Text.")

    message, options = calls[0]
    assert message["To"] == "andrei.rusu@usv.ro"
    assert message["Subject"] == "Cerere nouă: Microscop SEM"
    assert message.get_content().strip() == "Text."
    assert options["hostname"] == "smtp.test"
    assert options["port"] == 2525
    assert options["username"] == "rrm"
    assert options["start_tls"] is True


def test_sent_email_is_not_sent_again(db_session: Session) -> None:
    message = notify_andrei(db_session)
    smtp = FakeSmtp()

    deliver_emails(db_session, smtp, notification_ids=[message.id])
    deliver_emails(db_session, smtp, now=message.created_at + timedelta(days=1))

    assert len(smtp.sent_to_tests()) == 1


def test_failed_email_does_not_undo_the_operation(db_session: Session) -> None:
    db_session.execute(
        text("UPDATE reservations SET purpose = 'Operația KAN-112' WHERE id = :id"),
        {"id": RESERVATION_1048},
    )
    message = notify_andrei(db_session)

    deliver_emails(db_session, FakeSmtp(failures=1), notification_ids=[message.id])

    purpose = db_session.scalar(
        text("SELECT purpose FROM reservations WHERE id = :id"), {"id": RESERVATION_1048}
    )
    assert purpose == "Operația KAN-112"
    assert message.send_attempts == 1
    assert rows_for(db_session, message.title)


def test_background_delivery_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken_factory() -> None:
        raise RuntimeError("baza nu răspunde")

    monkeypatch.setattr(outbox, "get_email_sender", FakeSmtp)
    monkeypatch.setattr(outbox, "get_session_factory", broken_factory)

    deliver_after_commit([1])
    outbox.retry_pending_emails()


def test_nothing_is_sent_without_smtp_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_factory() -> None:
        raise AssertionError("fără SMTP nu se deschide nicio sesiune")

    monkeypatch.setattr(outbox, "get_email_sender", lambda: None)
    monkeypatch.setattr(outbox, "get_session_factory", unexpected_factory)

    deliver_after_commit([1])
    outbox.retry_pending_emails()


def test_next_attempt_is_counted_from_creation() -> None:
    message = Notification(created_at=datetime(2026, 11, 8, 19, 45), send_attempts=0)
    pauses = (5, 15, 60)

    expected = [0, 5, 20, 80]
    for attempts, minutes in enumerate(expected):
        message.send_attempts = attempts
        assert outbox.next_attempt_at(message, pauses) == message.created_at + timedelta(
            minutes=minutes
        )
    message.send_attempts = 4
    assert outbox.next_attempt_at(message, pauses) is None
