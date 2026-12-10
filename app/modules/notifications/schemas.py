"""Schemele JSON ale notificărilor, cu aceleași nume ca în `rrm-api.yaml`."""

from datetime import datetime

from app.modules.resources.schemas import ApiModel, PageMeta


class NotificationOut(ApiModel):
    """O notificare in-app (`Notification`)."""

    id: int
    type: str
    title: str
    body: str
    reservation_id: int | None
    maintenance_id: int | None
    created_at: datetime
    read_at: datetime | None


class NotificationPage(ApiModel):
    """O pagină de notificări, cu numărul celor necitite (`NotificationPage`)."""

    content: list[NotificationOut]
    page: PageMeta
    unread_count: int
