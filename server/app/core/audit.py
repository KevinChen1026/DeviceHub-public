"""Audit trail for changes to devices and tokens (settings page, devicehub-admin)."""

from sqlalchemy.orm import Session

from app.models.audit import AuditLog

CLI_ACTOR = "cli"


def record(
    session: Session, actor: str, action: str, subject: str, detail: str | None = None
) -> None:
    """Add a row to the caller's transaction, so it is saved only if the change is."""
    session.add(AuditLog(actor=actor, action=action, subject=subject[:64], detail=detail))
