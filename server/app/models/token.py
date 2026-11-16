from datetime import datetime

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutil import utcnow
from app.models.base import Base, UTCDateTime

TOKEN_TYPE_AGENT = "agent"
TOKEN_TYPE_SERVICE = "service"


class ApiToken(Base):
    """Credential for an agent or a service such as the Discord bot (plan 9.9).

    Only the SHA-256 hash is stored. Tokens are high-entropy random values, so
    a fast hash is sufficient and keeps the per-heartbeat lookup cheap.
    """

    __tablename__ = "api_tokens"
    # Ids are never reused (migration 0011).
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    token_type: Mapped[str] = mapped_column(String(16))
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_prefix: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
