"""Phase 2: GET /health must report a running IOSRecorder service."""
import sys

from http_common import request, run_test


def test_http_health():
    resp, payload = request("GET", "/health")
    assert resp.status_code == 200, f"status={resp.status_code}"
    assert isinstance(payload, dict), f"body={payload!r}"
    assert payload.get("status") == "ok", f"body={payload!r}"
    assert payload.get("service") == "IOSRecorder", f"body={payload!r}"
    assert payload.get("version"), f"body={payload!r}"
    assert payload.get("bundle_id") == "com.apple.springboard", f"body={payload!r}"
    assert isinstance(payload.get("recording"), bool), f"body={payload!r}"


if __name__ == "__main__":
    sys.exit(run_test(test_http_health))
