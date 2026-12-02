"""Audit trail: changes to devices and tokens (settings page, devicehub-admin),
backups and wake requests."""

from sqlalchemy.orm import Session

from app.models.audit import AuditLog

CLI_ACTOR = "cli"

# A wake (Wake-on-LAN) request. The task row has who asked too, but it is
# deleted with its device; this entry is not. The other actions are in
# models/audit.py.
AUDIT_WAKE_REQUESTED = "wake_requested"
# Power actions over SSH (plan 6.2): who asked for what, and the control-channel check.
AUDIT_SLEEP_REQUESTED = "sleep_requested"
AUDIT_POWER_CHECK = "power_check"
# Shutdown: asked for, cancelled during its countdown (or given up while the
# user was asked to decide), and forced when the device still ran after it.
AUDIT_SHUTDOWN_REQUESTED = "shutdown_requested"
AUDIT_SHUTDOWN_ABORTED = "shutdown_aborted"
AUDIT_SHUTDOWN_FORCED = "shutdown_forced"


def record(
    session: Session, actor: str, action: str, subject: str, detail: str | None = None
) -> None:
    """Add a row to the caller's transaction, so it is saved only if the change is."""
    session.add(AuditLog(actor=actor, action=action, subject=subject[:64], detail=detail))
