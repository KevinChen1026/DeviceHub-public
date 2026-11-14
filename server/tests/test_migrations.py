import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app.config import SERVER_DIR


def _upgrade(url: str, revision: str) -> None:
    config = Config(str(SERVER_DIR / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, revision)


def test_lan_addresses_move_out_of_the_tailscale_column(tmp_path):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    _upgrade(url, "0004")
    engine = sa.create_engine(url)
    rows = [
        ("LAN", "192.168.0.123", None),
        ("TAILNET", "100.101.102.103", None),
        ("MAGICDNS", "nas.tail1234.ts.net", None),
        ("BOTH", "10.0.0.9", "192.168.0.50"),
    ]
    with engine.begin() as conn:
        for name, tailscale, lan in rows:
            conn.execute(
                sa.text(
                    "INSERT INTO devices (name, device_type, tailscale_address, lan_ip, "
                    "wol_enabled, power_control, enabled, created_at, updated_at) "
                    "VALUES (:n, 'desktop', :t, :l, 0, 'none', 1, '2026-11-14', '2026-11-14')"
                ),
                {"n": name, "t": tailscale, "l": lan},
            )

    _upgrade(url, "head")

    with engine.connect() as conn:
        got = {
            name: (tailscale, lan)
            for name, tailscale, lan in conn.execute(
                sa.text("SELECT name, tailscale_address, lan_ip FROM devices")
            )
        }
    engine.dispose()
    assert got == {
        "LAN": (None, "192.168.0.123"),
        "TAILNET": ("100.101.102.103", None),
        "MAGICDNS": ("nas.tail1234.ts.net", None),
        # lan_ip already set: left alone rather than overwritten.
        "BOTH": ("10.0.0.9", "192.168.0.50"),
    }
