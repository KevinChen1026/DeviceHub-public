"""Sends heartbeats to the DeviceHub server.

The agent only ever makes outbound requests; it never listens on a port.
"""

import httpx

from devicehub_shared import Heartbeat, HeartbeatResponse

# Server text copied into log lines is cut to this many characters.
DETAIL_MAX_CHARS = 300


def snippet(text: str, limit: int = DETAIL_MAX_CHARS) -> str:
    """Single-line, length-limited text that is safe to put in a log line."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "..."


class ReportError(Exception):
    """A heartbeat could not be delivered. `fatal` means retrying will not help
    until the configuration (usually the token) is fixed."""

    def __init__(self, message: str, *, fatal: bool = False) -> None:
        super().__init__(message)
        self.fatal = fatal


def next_delay(interval_s: float, consecutive_failures: int, max_backoff_s: float) -> float:
    """Normal interval when healthy, exponential backoff while failing."""
    if consecutive_failures <= 0:
        return interval_s
    # Cap the exponent as well so a long outage cannot overflow the float.
    return min(interval_s * 2 ** min(consecutive_failures, 16), max_backoff_s)


class Reporter:
    def __init__(self, server_url: str, token: str, timeout_s: float = 10) -> None:
        self._client = httpx.Client(
            base_url=server_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout_s,
        )

    def send(self, heartbeat: Heartbeat) -> HeartbeatResponse:
        try:
            response = self._client.post(
                "/api/agent/heartbeat", json=heartbeat.model_dump(mode="json")
            )
        except httpx.HTTPError as exc:
            raise ReportError(f"cannot reach server: {exc.__class__.__name__}: {exc}") from exc

        status = response.status_code
        if status in (401, 403):
            raise ReportError(f"server rejected the agent token (HTTP {status})", fatal=True)
        if status in (400, 422):
            # The payload itself was refused; say why (never log headers or the token).
            raise ReportError(
                f"server rejected the heartbeat (HTTP {status}): {snippet(response.text)}",
                fatal=True,
            )
        if status != 200:
            raise ReportError(f"unexpected response: HTTP {status}")
        try:
            return HeartbeatResponse.model_validate(response.json())
        except ValueError as exc:  # bad JSON, bad encoding, or a schema mismatch
            raise ReportError(
                "unreadable response from server (HTTP 200): "
                f"{exc.__class__.__name__}: {snippet(str(exc), 200)}"
            ) from exc

    def close(self) -> None:
        self._client.close()
