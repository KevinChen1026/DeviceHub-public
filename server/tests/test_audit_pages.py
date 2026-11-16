"""Paging through the audit trail (it keeps two years; the page shows 100 at a time)."""

from datetime import UTC, datetime, timedelta

from app.models import AuditLog

AUDIT = "/api/settings/audit"
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _add(client, count: int, *, same_time: bool = False) -> None:
    with client.app.state.session_factory.begin() as session:
        for i in range(count):
            at = T0 if same_time else T0 + timedelta(minutes=i)
            session.add(
                AuditLog(occurred_at=at, actor="cli", action="device_added", subject=str(i))
            )


def _subjects(body) -> list[str]:
    return [e["subject"] for e in body["entries"]]


def test_the_default_call_is_unchanged_plus_the_paging_fields(client):
    _add(client, 120)
    body = client.get(AUDIT).json()
    assert set(body) == {"entries", "has_more", "next_before"}
    assert _subjects(body) == [str(i) for i in range(119, 19, -1)]
    assert body["has_more"] is True
    assert body["next_before"] == body["entries"][-1]["id"]
    assert set(body["entries"][0]) == {"id", "occurred_at", "actor", "action", "subject", "detail"}


def test_a_short_trail_has_no_more(client):
    _add(client, 3)
    body = client.get(AUDIT).json()
    assert (_subjects(body), body["has_more"], body["next_before"]) == (
        ["2", "1", "0"],
        False,
        None,
    )
    # Exactly a full page: no next page either.
    body = client.get(AUDIT, params={"limit": 3}).json()
    assert (body["has_more"], body["next_before"]) == (False, None)


def test_paging_walks_every_entry_once_newest_first(client):
    _add(client, 25)
    seen, before = [], None
    while True:
        params = {"limit": 10, **({"before": before} if before else {})}
        body = client.get(AUDIT, params=params).json()
        seen += _subjects(body)
        if not body["has_more"]:
            assert body["next_before"] is None
            break
        before = body["next_before"]
    assert seen == [str(i) for i in range(24, -1, -1)]


def test_entries_at_the_same_instant_are_paged_by_id(client):
    _add(client, 7, same_time=True)
    first = client.get(AUDIT, params={"limit": 4}).json()
    rest = client.get(AUDIT, params={"limit": 4, "before": first["next_before"]}).json()
    assert _subjects(first) + _subjects(rest) == [str(i) for i in range(6, -1, -1)]
    assert rest["has_more"] is False


def test_order_follows_the_time_not_the_id(client):
    # A clock set back: a later id with an earlier time sorts after it.
    with client.app.state.session_factory.begin() as session:
        session.add(
            AuditLog(occurred_at=T0 + timedelta(hours=1), actor="a", action="x", subject="late")
        )
        session.add(AuditLog(occurred_at=T0, actor="a", action="x", subject="early"))
        session.add(
            AuditLog(occurred_at=T0 + timedelta(hours=2), actor="a", action="x", subject="last")
        )
    first = client.get(AUDIT, params={"limit": 1}).json()
    second = client.get(AUDIT, params={"limit": 1, "before": first["next_before"]}).json()
    third = client.get(AUDIT, params={"limit": 1, "before": second["next_before"]}).json()
    assert _subjects(first) + _subjects(second) + _subjects(third) == ["last", "late", "early"]
    assert third["has_more"] is False


def test_new_entries_do_not_shift_later_pages(client):
    _add(client, 6)
    first = client.get(AUDIT, params={"limit": 3}).json()
    with client.app.state.session_factory.begin() as session:
        session.add(
            AuditLog(occurred_at=T0 + timedelta(days=1), actor="a", action="x", subject="new")
        )
    rest = client.get(AUDIT, params={"limit": 3, "before": first["next_before"]}).json()
    assert _subjects(rest) == ["2", "1", "0"]


def test_limits_and_unknown_cursors(client):
    _add(client, 2)
    assert client.get(AUDIT, params={"limit": 501}).status_code == 422
    assert client.get(AUDIT, params={"limit": 0}).status_code == 422
    assert client.get(AUDIT, params={"before": 0}).status_code == 422
    assert client.get(AUDIT, params={"limit": 500}).status_code == 200
    gone = client.get(AUDIT, params={"before": 999})
    assert gone.status_code == 400
    assert "重新載入" in gone.json()["detail"]
