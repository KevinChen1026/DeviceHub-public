"""Sends heartbeats to the DeviceHub server.

The agent only ever makes outbound requests; it never listens on a port.
"""

import httpx

from devicehub_shared import Heartbeat, HeartbeatResponse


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

        if response.status_code in (401, 403):
            raise ReportError(
                f"server rejected the agent token (HTTP {response.status_code})", fatal=True
            )
        if response.status_code == 400:
            raise ReportError(f"server rejected the heartbeat: {response.text}", fatal=True)
        if response.status_code != 200:
            raise ReportError(f"unexpected response: HTTP {response.status_code}")
        return HeartbeatResponse.model_validate(response.json())

    def close(self) -> None:
        self._client.close()
