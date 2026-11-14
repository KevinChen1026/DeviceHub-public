import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app.config import SERVER_DIR


def _upgrade(url: str, revision: str) -> None:
    config = Config(str(SERVER_DIR / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, revision)


def _downgrade(url: str, revision: str) -> None:
    config = Config(str(SERVER_DIR / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", url)
    command.downgrade(config, revision)


def test_existing_devices_are_not_the_server_and_only_one_can_be(tmp_path):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    _upgrade(url, "0008")
    engine = sa.create_engine(url)
    insert = sa.text(
        "INSERT INTO devices (name, device_type, network_location, wol_enabled, "
        "power_control, enabled, created_at, updated_at) "
        "VALUES (:n, 'raspberry_pi', 'home', 0, 'none', 1, '2026-11-14', '2026-11-14')"
    )
    with engine.begin() as conn:
        conn.execute(insert, [{"n": "PI"}, {"n": "PI-2"}])
        conn.execute(
            sa.text(
                "INSERT INTO metrics (device_id, collected_at, sample_count, cpu_percent) "
                "VALUES (1, '2026-11-14', 4, 12.5)"
            )
        )

    _upgrade(url, "0009")

    with engine.begin() as conn:
        assert conn.execute(sa.text("SELECT name, is_server FROM devices ORDER BY id")).all() == [
            ("PI", 0),
            ("PI-2", 0),
        ]
        # Rows written before the columns existed read as "not measured".
        assert conn.execute(sa.text("SELECT cpu_temp_c, disk_write_bps FROM metrics")).all() == [
            (None, None)
        ]
        # An insert that does not name the column gets the default.
        conn.execute(insert, {"n": "PI-3"})
        conn.execute(sa.text("UPDATE devices SET is_server = 1 WHERE name = 'PI'"))
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        conn.execute(sa.text("UPDATE devices SET is_server = 1 WHERE name = 'PI-2'"))
    engine.dispose()

    _downgrade(url, "0008")

    engine = sa.create_engine(url)
    columns = {c["name"] for c in sa.inspect(engine).get_columns("devices")}
    metric_columns = {c["name"] for c in sa.inspect(engine).get_columns("metrics")}
    with engine.connect() as conn:
        kept = conn.execute(sa.text("SELECT count(*) FROM devices")).scalar()
        kept_metrics = conn.execute(sa.text("SELECT count(*) FROM metrics")).scalar()
    engine.dispose()
    assert "is_server" not in columns
    assert not {"cpu_temp_c", "disk_write_bps"} & metric_columns
    assert (kept, kept_metrics) == (3, 1)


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
