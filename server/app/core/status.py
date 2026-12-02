"""Overall device status from network reachability and agent heartbeat (plan 5.3).

Pure functions: no clock, no database. The StateStore feeds them the debounced
inputs and records the transitions.
"""

from datetime import datetime

ONLINE = "online"
PARTIAL = "partial"
OFFLINE = "offline"
UNKNOWN = "unknown"

NET_OK = "ok"
NET_FAIL = "fail"

AGENT_OK = "ok"
AGENT_TIMEOUT = "timeout"
AGENT_UNKNOWN = "unknown"

# Why a device has its status. Stored in status_history.reason; the dashboard
# turns these into sentences.
REASON_ALL_OK = "all_ok"
REASON_AGENT_SILENT = "agent_silent"  # reachable, but no heartbeat
REASON_PROBE_FAILED = "probe_failed"  # heartbeat arrives, probe port does not answer
REASON_UNREACHABLE = "unreachable"  # probe fails and (if expected) no heartbeat
REASON_NO_HEARTBEAT = "no_heartbeat"  # no probe configured and the heartbeat stopped
REASON_NO_DATA = "no_data"
REASON_DISABLED = "disabled"  # not monitored (devices.enabled is off); status is unknown
# Put to sleep or shut down by a power task of this server, which saw it go
# offline; holds until the device is back (StateStore.mark_powered_off).
REASON_POWERED_OFF = "powered_off"

# Device types that never run an agent; everything else is expected to report.
AGENTLESS_TYPES = frozenset({"nas"})


def agent_state(last_seen_at: datetime | None, now: datetime, timeout_s: float) -> str:
    if last_seen_at is None:
        return AGENT_UNKNOWN
    return AGENT_OK if (now - last_seen_at).total_seconds() <= timeout_s else AGENT_TIMEOUT


def evaluate(
    network: str | None, agent: str, expects_agent: bool, powered_off: bool = False
) -> tuple[str, str]:
    """Return (overall status, reason).

    `network` is NET_OK, NET_FAIL, or None when there is no verdict: the device
    has no probe target, or too few probes have run to call it either way.
    `powered_off`: this server turned the device off and it has not shown that
    it is back yet; neither a heartbeat from just before nor a probe verdict
    still catching up says otherwise.
    """
    if powered_off:
        return OFFLINE, REASON_POWERED_OFF
    if not expects_agent:
        if network == NET_OK:
            return ONLINE, REASON_ALL_OK
        if network == NET_FAIL:
            return OFFLINE, REASON_UNREACHABLE
        return UNKNOWN, REASON_NO_DATA

    if agent == AGENT_OK:
        if network == NET_FAIL:
            return PARTIAL, REASON_PROBE_FAILED
        return ONLINE, REASON_ALL_OK
    if network == NET_OK:
        return PARTIAL, REASON_AGENT_SILENT
    if network == NET_FAIL:
        return OFFLINE, REASON_UNREACHABLE
    if agent == AGENT_TIMEOUT:
        return OFFLINE, REASON_NO_HEARTBEAT
    return UNKNOWN, REASON_NO_DATA
