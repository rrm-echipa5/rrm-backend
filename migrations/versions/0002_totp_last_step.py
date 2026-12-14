"""Pasul ultimului cod TOTP acceptat, ca un cod să nu poată fi folosit de două ori (KAN-246).

Revizia: 0002
Revizia anterioară: 0001
Creată: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Adaugă coloana `users.totp_last_step`."""
    op.add_column("users", sa.Column("totp_last_step", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    """Șterge coloana `users.totp_last_step`."""
    op.drop_column("users", "totp_last_step")
