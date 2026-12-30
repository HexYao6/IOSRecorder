#!/usr/bin/env python3
"""Phase 2 HTTP automation tests for IOSRecorder.

Talks to the HTTP service through the USB iproxy mapping on 127.0.0.1:18080.
Always bypasses system proxies so local USB forwarding is never proxied.
"""
import json
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import validate_json  # noqa: E402
from control_lease import ControlLease  # noqa: E402

_lease = ControlLease().start()
_lease_deadline = time.time() + 8.0
while time.time() < _lease_deadline and not _lease.connected:
    time.sleep(0.05)

BASE_URL = "http://127.0.0.1:18080"
TIMEOUT = 10
REPORT_DIR = ROOT / "reports"

session = requests.Session()
session.trust_env = False

results = []


def check(name, condition, detail=""):
    ok = bool(condition)
    results.append({"name": name, "ok": ok, "detail": detail})
    print(("PASS" if ok else "FAIL") + " - " + name + ((" :: " + detail) if detail else ""))
    return ok


def request(method, path, **kwargs):
    kwargs.setdefault("timeout", TIMEOUT)
    if path == "/record/start" and isinstance(kwargs.get("json"), dict):
        body = dict(kwargs["json"])
        body.setdefault("client_id", _lease.client_id)
        body.setdefault("idle_timeout_s", 0)
        body.setdefault("max_duration_s", 0)
        body.setdefault("max_actions", 0)
        kwargs["json"] = body
    resp = session.request(method, BASE_URL + path, **kwargs)
    try:
        payload = resp.json()
    except ValueError:
        payload = None
    return resp, payload


def expect_error(name, resp, payload, status, code):
    ok_status = resp.status_code == status
    ok_code = isinstance(payload, dict) and isinstance(payload.get("error"), dict) and payload["error"].get("code") == code
    ok_msg = isinstance(payload, dict) and isinstance(payload.get("error"), dict) and isinstance(payload["error"].get("message"), str) and payload["error"]["message"]
    check(name, ok_status and ok_code and ok_msg,
          f"status={resp.status_code} body={json.dumps(payload, ensure_ascii=False)[:200]}")


def main():
    # Reset any leftover session so the run is deterministic.
    request("POST", "/record/stop")

    resp, payload = request("GET", "/health")
    check("health returns 200", resp.status_code == 200, f"status={resp.status_code}")
    check("health status ok", isinstance(payload, dict) and payload.get("status") == "ok", str(payload)[:200])
    check("health service name", isinstance(payload, dict) and payload.get("service") == "IOSRecorder", str(payload)[:200])
    check("health reports version", isinstance(payload, dict) and bool(payload.get("version")), str(payload)[:200])
    check("health reports bundle_id", isinstance(payload, dict) and payload.get("bundle_id") == "com.apple.springboard", str(payload)[:200])

    resp, payload = request("GET", "/record/status")
    check("status returns 200", resp.status_code == 200, f"status={resp.status_code}")
    check("status has recording bool", isinstance(payload, dict) and isinstance(payload.get("recording"), bool), str(payload)[:200])

    resp, payload = request("POST", "/record/start")
    expect_error("start without body -> 400 invalid_json", resp, payload, 400, "invalid_json")

    resp, payload = request("POST", "/record/start", data="{not json", headers={"Content-Type": "application/json"})
    expect_error("start with malformed json -> 400 invalid_json", resp, payload, 400, "invalid_json")

    resp, payload = request("POST", "/record/start", json={"scope": "springboard", "events": ["click"]})
    expect_error("start with invalid scope -> 400 invalid_scope", resp, payload, 400, "invalid_scope")

    resp, payload = request("POST", "/record/start", json={"scope": "all"})
    expect_error("start without events -> 400 invalid_events", resp, payload, 400, "invalid_events")

    resp, payload = request("POST", "/record/start", json={"scope": "all", "events": ["tap"]})
    expect_error("start with unsupported event -> 400 invalid_events", resp, payload, 400, "invalid_events")

    resp, payload = request("POST", "/record/start", json={"scope": "all", "events": ["click", "swipe", "long_press"]})
    started_ok = (
        resp.status_code == 200
        and isinstance(payload, dict)
        and payload.get("status") == "recording"
        and isinstance(payload.get("session_id"), str)
        and len(payload.get("session_id")) > 0
        and payload.get("scope") == "all"
        and payload.get("events") == ["click", "swipe", "long_press"]
    )
    check("start valid session -> 200 recording", started_ok, f"status={resp.status_code} body={str(payload)[:200]}")
    session_id = payload.get("session_id") if isinstance(payload, dict) else None

    resp, payload = request("POST", "/record/start", json={"scope": "all", "events": ["click"]})
    expect_error("start duplicate session -> 409 already_recording", resp, payload, 409, "already_recording")

    resp, payload = request("GET", "/record/status")
    check("status while recording",
          resp.status_code == 200 and isinstance(payload, dict)
          and payload.get("recording") is True
          and payload.get("session_id") == session_id
          and payload.get("action_count") == 0,
          f"status={resp.status_code} body={str(payload)[:200]}")

    resp, payload = request("GET", "/record/export")
    schema_errors = validate_json.validate_document(payload) if isinstance(payload, dict) else ["not a JSON object"]
    check("export while recording returns schema-valid document",
          resp.status_code == 200 and isinstance(payload, dict)
          and payload.get("session_id") == session_id
          and isinstance(payload.get("actions"), list)
          and not schema_errors,
          f"status={resp.status_code} body={str(payload)[:200]} schema={schema_errors[:3]}")
    check("phase 2 export has no simulated actions", isinstance(payload, dict) and payload.get("actions") == [], str(payload)[:200])

    resp, payload = request("POST", "/record/stop")
    check("stop active session -> 200 stopped",
          resp.status_code == 200 and isinstance(payload, dict)
          and payload.get("status") == "stopped"
          and payload.get("session_id") == session_id
          and payload.get("action_count") == 0,
          f"status={resp.status_code} body={str(payload)[:200]}")

    resp, payload = request("POST", "/record/stop")
    expect_error("stop without active session -> 409 not_recording", resp, payload, 409, "not_recording")

    resp, payload = request("GET", "/record/export")
    check("export after stop keeps session",
          resp.status_code == 200 and isinstance(payload, dict)
          and payload.get("session_id") == session_id
          and payload.get("actions") == [],
          f"status={resp.status_code} body={str(payload)[:200]}")

    resp, payload = request("GET", "/nope")
    expect_error("unknown endpoint -> 404 not_found", resp, payload, 404, "not_found")

    resp, payload = request("GET", "/record/start")
    expect_error("wrong method GET /record/start -> 405", resp, payload, 405, "method_not_allowed")

    resp, payload = request("POST", "/record/status")
    expect_error("wrong method POST /record/status -> 405", resp, payload, 405, "method_not_allowed")

    passed = sum(1 for r in results if r["ok"])
    failed = len(results) - passed
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    report = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "base_url": BASE_URL,
        "total": len(results),
        "passed": passed,
        "failed": failed,
        "results": results,
    }
    (REPORT_DIR / "http-test-report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    lines = [f"IOSRecorder HTTP test report {report['time']}", f"base_url: {BASE_URL}", f"passed: {passed}/{len(results)}, failed: {failed}", ""]
    for r in results:
        lines.append(("PASS" if r["ok"] else "FAIL") + " - " + r["name"] + ((" :: " + r["detail"]) if r["detail"] and not r["ok"] else ""))
    (REPORT_DIR / "http-test-report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"SUMMARY: passed={passed} failed={failed} total={len(results)}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
