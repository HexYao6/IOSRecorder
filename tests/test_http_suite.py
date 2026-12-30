#!/usr/bin/env python3
"""Phase 4 wrapper: runs the HTTP test scripts and records their results
into the unified phase 4 report (reports/test-report.json / .txt).

Run this when no interactive touch test is in progress, because
scripts/test_http.py resets the active recording session.
"""
import json
import subprocess
import sys

import phase4_common as common

SIMPLE_TESTS = [
    ("http_health", "tests/test_http_health.py"),
    ("record_start", "tests/test_record_start.py"),
    ("export", "tests/test_export.py"),
]


def run_script(path, timeout=120):
    started = common.now_iso()
    proc = subprocess.run(
        [sys.executable, str(path)],
        cwd=str(common.ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    output = (proc.stdout or "")
    if proc.stderr:
        output += "\n[stderr]\n" + proc.stderr
    return proc.returncode, output, started


def save_output_log(name, output):
    common.LOGS_DIR.mkdir(parents=True, exist_ok=True)
    path = common.LOGS_DIR / name
    path.write_text(output, encoding="utf-8")
    return common.rel(path)


def checks_from_output(rc, output):
    checks = []
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("PASS - "):
            checks.append({"name": line[7:].strip(), "ok": True, "detail": ""})
        elif line.startswith("FAIL - "):
            checks.append({"name": line[7:].strip(), "ok": False, "detail": line[7:].strip()})
    if not checks:
        checks.append({"name": "script executed", "ok": rc == 0,
                       "detail": (output.strip()[:300] or "no output")})
    elif rc != 0 and all(c["ok"] for c in checks):
        checks.append({"name": "script exit code", "ok": False, "detail": "returncode=%d" % rc})
    return checks


def main():
    overall_failed = 0

    for test_id, relpath in SIMPLE_TESTS:
        rc, output, started = run_script(common.ROOT / relpath)
        checks = checks_from_output(rc, output)
        log_path = save_output_log("%s-http-output.txt" % test_id, output)
        failed = common.record_result(
            test_id, checks, logs=[log_path], started_at=started,
            extra={"script": relpath, "returncode": rc},
        )
        overall_failed += failed

    rc, output, started = run_script(common.ROOT / "scripts" / "test_http.py")
    log_path = save_output_log("http_automation-output.txt", output)
    report_path = common.REPORTS / "http-test-report.json"
    checks = []
    if report_path.exists():
        try:
            data = json.loads(report_path.read_text(encoding="utf-8"))
            for item in data.get("results", []):
                checks.append({
                    "name": str(item.get("name", "")),
                    "ok": bool(item.get("ok")),
                    "detail": str(item.get("detail", "")),
                })
        except Exception as exc:  # noqa: BLE001
            checks.append({"name": "parse http-test-report.json", "ok": False,
                           "detail": "%s: %s" % (type(exc).__name__, exc)})
    if not checks:
        checks.append({"name": "scripts/test_http.py executed", "ok": rc == 0,
                       "detail": output.strip()[-300:] or "no report produced"})
    elif rc != 0 and all(c["ok"] for c in checks):
        checks.append({"name": "scripts/test_http.py exit code", "ok": False, "detail": "returncode=%d" % rc})

    logs = [log_path]
    if (common.REPORTS / "http-test-report.txt").exists():
        logs.append(common.rel(common.REPORTS / "http-test-report.txt"))
    failed = common.record_result(
        "http_automation", checks, logs=logs, started_at=started,
        extra={"script": "scripts/test_http.py", "returncode": rc},
    )
    overall_failed += failed

    print("HTTP_SUITE_%s" % ("OK" if overall_failed == 0 else "FAILED"))
    return 1 if overall_failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        common.record_error("http_automation", "%s: %s" % (type(exc).__name__, exc))
        print("FAIL - unexpected error: %s: %s" % (type(exc).__name__, exc))
        sys.exit(1)
