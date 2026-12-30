#!/usr/bin/env python3
"""Holds an IOSRecorder control-channel lease (device port 18082) for
interactive phase-4 tests.

Interactive tests start a recording in one process (``start``) and validate it
in another (``finish``). Starting in 0.4.6 the device only records while the
control client that started the session stays connected (5s ping timeout + 5s
grace, otherwise the recording is discarded). This helper keeps that lease
alive in the background until the test harness stops it (stop file / process
kill) or it has been idle without an active recording for a while.

Usage: control_lease_keeper.py <client_id> [ready_file] [stop_file]
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from control_lease import ControlLease  # noqa: E402

HTTP_STATUS_URL = "http://127.0.0.1:18080/record/status"
IDLE_EXIT_SECONDS = 20.0
CONNECT_GIVE_UP_SECONDS = 12.0


def _opener():
    # Never route the USB tunnel through a system proxy.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _recording_active(opener):
    """True/False from the device HTTP status, or None when unreachable."""
    try:
        with opener.open(HTTP_STATUS_URL, timeout=2.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return bool(payload.get("recording"))
    except Exception:  # noqa: BLE001
        return None


def main():
    if len(sys.argv) < 2:
        print("usage: control_lease_keeper.py <client_id> [ready_file] [stop_file]")
        return 2
    client_id = sys.argv[1]
    ready_path = Path(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2] else None
    stop_path = Path(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3] else None

    lease = ControlLease(client_id=client_id)
    lease.start()
    deadline = time.time() + CONNECT_GIVE_UP_SECONDS
    while time.time() < deadline and not lease.connected:
        time.sleep(0.05)
    if lease.connected and ready_path is not None:
        try:
            ready_path.write_text("ready", encoding="utf-8")
        except OSError:
            pass

    opener = _opener()
    quiet_since = None
    started = time.time()
    while True:
        if stop_path is not None and stop_path.exists():
            break
        active = _recording_active(opener)
        now = time.time()
        if active is True:
            quiet_since = None
        elif active is False:
            if quiet_since is None:
                quiet_since = now
            elif now - quiet_since >= IDLE_EXIT_SECONDS:
                break
        if not lease.connected and now - started > CONNECT_GIVE_UP_SECONDS + 10.0:
            # Could never (re)connect; do not linger forever.
            break
        time.sleep(0.5)
    lease.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
