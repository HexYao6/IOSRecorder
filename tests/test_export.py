"""Phase 2: GET /record/export returns a schema-valid recording document."""
import sys

from http_common import request, reset_session, run_test, validate_json


def test_export():
    reset_session()

    resp, payload = request("GET", "/record/export")
    if resp.status_code == 404:
        # Fresh service with no session yet is expected to report no_session.
        assert payload["error"]["code"] == "no_session", f"body={payload!r}"
    else:
        assert resp.status_code == 200, f"status={resp.status_code} body={payload!r}"
        assert not validate_json.validate_document(payload), f"body={payload!r}"

    resp, payload = request("POST", "/record/start", json={"scope": "all", "events": ["click", "swipe", "long_press"]})
    assert resp.status_code == 200, f"status={resp.status_code} body={payload!r}"
    session_id = payload["session_id"]

    resp, payload = request("GET", "/record/export")
    assert resp.status_code == 200, f"status={resp.status_code} body={payload!r}"
    assert payload.get("session_id") == session_id, f"body={payload!r}"
    assert isinstance(payload.get("actions"), list), f"body={payload!r}"
    errors = validate_json.validate_document(payload)
    assert not errors, f"schema errors={errors}"

    resp, _ = request("POST", "/record/stop")
    assert resp.status_code == 200, f"status={resp.status_code}"

    resp, payload = request("GET", "/record/export")
    assert resp.status_code == 200, f"status={resp.status_code} body={payload!r}"
    assert payload.get("session_id") == session_id, f"body={payload!r}"
    assert not validate_json.validate_document(payload), f"body={payload!r}"


if __name__ == "__main__":
    sys.exit(run_test(test_export))
