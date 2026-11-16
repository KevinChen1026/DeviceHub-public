"""Device names are unique regardless of case (Desktop and desktop are one name).

The database's unique index compares names exactly; this check runs before
it, on the settings page and in devicehub-admin. Names are compared in Python
with str.casefold(), which handles any script (SQLite's lower() and NOCASE
only fold ASCII). Rows that already clash from before this rule are left as
they are: only adding a device, or renaming one, into a clash is refused.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Device
from app.schemas.settings import name_key


def clashing_name(session: Session, name: str, device_id: int | None = None) -> str | None:
    """The name of another device that `name` would duplicate, or None.

    `device_id` is the device being edited; it does not clash with itself.
    """
    key = name_key(name)
    for other_id, other_name in session.execute(select(Device.id, Device.name)):
        if other_id != device_id and name_key(other_name) == key:
            return other_name
    return None
