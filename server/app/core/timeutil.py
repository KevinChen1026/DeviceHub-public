from datetime import UTC, datetime


def utcnow() -> datetime:
    """Timezone-aware current time. All stored times are UTC (plan 9.0)."""
    return datetime.now(UTC)
