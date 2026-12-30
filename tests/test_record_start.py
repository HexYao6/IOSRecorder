"""Phase 2: /record/start, /record/status and /record/stop lifecycle."""
import sys

from http_common import client_id, request, reset_session, run_test


def test_record_start():
    reset_session()

    cid = client_id()
    # inject=False + explicit client_id so the device applies its own 0.4.6 defaults
    resp, payload = request("POST", "/record/start", inject=False,
                            json={"scope": "all", "events": ["click", "swipe", "long_press"], "client_id": cid})
    assert resp.status_code == 200, f"status={resp.status_code} body={payload!r}"
    assert payload.get("status") == "recording", f"body={payload!r}"
    session_id = payload.get("session_id")
    assert isinstance(session_id, str) and session_id, f"body={payload!r}"
    # 0.4.6 guardrail defaults echoed back by the device
    assert payload.get("idle_timeout_s") == 30, f"body={payload!r}"
    assert payload.get("max_duration_s") == 3600, f"body={payload!r}"
    assert payload.get("max_actions") == 50000, f"body={payload!r}"
    assert payload.get("client_id") == cid, f"body={payload!r}"

    resp, payload = request("POST", "/record/start", inject=False,
                            json={"scope": "all", "events": ["click"], "client_id": cid})
    assert resp.status_code == 409, f"status={resp.status_code} body={payload!r}"
    assert payload["error"]["code"] == "already_recording", f"body={payload!r}"

    resp, payload = request("GET", "/record/status")
    assert resp.status_code == 200, f"status={resp.status_code}"
    assert payload.get("recording") is True, f"body={payload!r}"
    assert payload.get("session_id") == session_id, f"body={payload!r}"

    resp, payload = request("POST", "/record/stop")
    assert resp.status_code == 200, f"status={resp.status_code} body={payload!r}"
    assert payload.get("status") == "stopped", f"body={payload!r}"
    assert payload.get("session_id") == session_id, f"body={payload!r}"

    resp, payload = request("POST", "/record/stop")
    assert resp.status_code == 409, f"status={resp.status_code} body={payload!r}"
    assert payload["error"]["code"] == "not_recording", f"body={payload!r}"


def test_record_start_validation():
    reset_session()
    cases = [
        ({}, 400, "invalid_scope"),
        ({"scope": "springboard", "events": ["click"]}, 400, "invalid_scope"),
        ({"scope": "all"}, 400, "invalid_events"),
        ({"scope": "all", "events": []}, 400, "invalid_events"),
        ({"scope": "all", "events": ["tap"]}, 400, "invalid_events"),
    ]
    for body, status, code in cases:
        resp, payload = request("POST", "/record/start", json=body)
        assert resp.status_code == status, f"body={body!r} status={resp.status_code} resp={payload!r}"
        assert payload["error"]["code"] == code, f"body={body!r} resp={payload!r}"

    resp, payload = request("POST", "/record/start", data="{broken", headers={"Content-Type": "application/json"})
    assert resp.status_code == 400, f"status={resp.status_code} body={payload!r}"
    assert payload["error"]["code"] == "invalid_json", f"body={payload!r}"


def test_record_start_control_and_guardrails():
    """0.4.6: start requires the live control lease; guardrail args are validated."""
    reset_session()
    base = {"scope": "all", "events": ["click"]}

    # Missing client_id -> 409 no_client_connected (inject=False keeps the body as-is)
    resp, payload = request("POST", "/record/start", json=base, inject=False)
    assert resp.status_code == 409, f"status={resp.status_code} body={payload!r}"
    assert payload["error"]["code"] == "no_client_connected", f"body={payload!r}"

    # Wrong client_id while a lease is held -> 409 client_not_authorized
    resp, payload = request("POST", "/record/start", json=dict(base, client_id="not-the-lease"), inject=False)
    assert resp.status_code == 409, f"status={resp.status_code} body={payload!r}"
    assert payload["error"]["code"] == "client_not_authorized", f"body={payload!r}"

    # Guardrail validation errors
    cases = [
        ({"idle_timeout_s": 0.5}, "invalid_idle_timeout"),
        ({"idle_timeout_s": -1}, "invalid_idle_timeout"),
        ({"idle_timeout_s": 3601}, "invalid_idle_timeout"),
        ({"max_duration_s": -5}, "invalid_max_duration"),
        ({"max_duration_s": 90000}, "invalid_max_duration"),
        ({"max_actions": 10}, "invalid_max_actions"),
        ({"max_actions": 60000}, "invalid_max_actions"),
    ]
    for extra, code in cases:
        body = dict(base, **extra)
        # inject=True adds client_id + zero defaults; explicit keys still win
        resp, payload = request("POST", "/record/start", json=body)
        assert resp.status_code == 400, f"body={body!r} status={resp.status_code} resp={payload!r}"
        assert payload["error"]["code"] == code, f"body={body!r} resp={payload!r}"

    # Explicit guardrails are echoed back; disabling idle with 0 is accepted
    resp, payload = request("POST", "/record/start", json=dict(
        base, idle_timeout_s=12, max_duration_s=600, max_actions=2000))
    assert resp.status_code == 200, f"status={resp.status_code} body={payload!r}"
    assert payload.get("idle_timeout_s") == 12, f"body={payload!r}"
    assert payload.get("max_duration_s") == 600, f"body={payload!r}"
    assert payload.get("max_actions") == 2000, f"body={payload!r}"
    assert payload.get("client_id") == client_id(), f"body={payload!r}"
    resp, _ = request("POST", "/record/stop")
    assert resp.status_code == 200, f"status={resp.status_code}"

    resp, payload = request("POST", "/record/start", json=dict(base, idle_timeout_s=0, max_duration_s=0, max_actions=0))
    assert resp.status_code == 200, f"status={resp.status_code} body={payload!r}"
    assert payload.get("idle_timeout_s") == 0, f"body={payload!r}"
    assert payload.get("max_duration_s") == 0, f"body={payload!r}"
    assert payload.get("max_actions") == 50000, f"body={payload!r}"
    resp, _ = request("POST", "/record/stop")
    assert resp.status_code == 200, f"status={resp.status_code}"


if __name__ == "__main__":
    code = run_test(test_record_start)
    code |= run_test(test_record_start_validation)
    code |= run_test(test_record_start_control_and_guardrails)
    sys.exit(code)
