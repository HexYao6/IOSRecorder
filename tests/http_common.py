"""Shared helpers for phase 2 HTTP tests (no external test framework required)."""
import sys
import time
import uuid
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import validate_json  # noqa: E402
from control_lease import ControlLease  # noqa: E402

BASE_URL = "http://127.0.0.1:18080"
TIMEOUT = 10

_session = requests.Session()
_session.trust_env = False

# 0.4.6+: /record/start only works while a control client holds the device
# lease (port 18082), so the HTTP tests keep one alive for their lifetime.
_lease = ControlLease(client_id="http-tests-%s" % uuid.uuid4().hex[:8]).start()
# A previous test process may still look connected through the USB tunnel for
# up to ~2s (stale detection); wait long enough for the lease to take over.
_lease_deadline = time.time() + 8.0
while time.time() < _lease_deadline and not _lease.connected:
    time.sleep(0.05)


def request(method, path, inject=True, **kwargs):
    kwargs.setdefault("timeout", TIMEOUT)
    if inject and path == "/record/start" and isinstance(kwargs.get("json"), dict):
        body = dict(kwargs["json"])
        body.setdefault("client_id", _lease.client_id)
        body.setdefault("idle_timeout_s", 0)
        body.setdefault("max_duration_s", 0)
        body.setdefault("max_actions", 0)
        kwargs["json"] = body
    resp = _session.request(method, BASE_URL + path, **kwargs)
    try:
        payload = resp.json()
    except ValueError:
        payload = None
    return resp, payload


def client_id():
    return _lease.client_id


def reset_session():
    request("POST", "/record/stop")


def run_test(test_func):
    try:
        test_func()
    except AssertionError as exc:
        print("FAIL - " + str(exc))
        return 1
    except Exception as exc:  # connection errors and similar
        print("FAIL - unexpected error: " + type(exc).__name__ + ": " + str(exc))
        return 1
    print("PASS - " + test_func.__name__)
    return 0
