#!/usr/bin/env python3
"""Prints a short summary of reports/test-report.json (exit 1 on verdict FAIL)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    path = ROOT / "reports" / "test-report.json"
    if not path.exists():
        print("NO_REPORT: run some tests first")
        return 1
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print("BAD_REPORT: %s: %s" % (type(exc).__name__, exc))
        return 1
    summary = report.get("summary") or {}
    print("REPORT verdict=%s tests=%d/%d passed checks=%d/%d failed=%d generated=%s" % (
        report.get("verdict"), summary.get("tests_passed", 0), summary.get("tests_total", 0),
        summary.get("checks_passed", 0), summary.get("checks_total", 0),
        summary.get("checks_failed", 0), report.get("generated_at", "")))
    for test in report.get("tests") or []:
        print("  [%s] %s (%d/%d)" % (
            str(test.get("status", "?")).upper(), test.get("id"),
            test.get("checks_passed", 0), test.get("checks_total", 0)))
        for check in test.get("checks") or []:
            if not check.get("ok"):
                print("      FAIL: %s :: %s" % (check.get("name"), str(check.get("detail", ""))[:240]))
    pending = summary.get("pending_tests") or []
    if pending:
        print("PENDING (interactive or not yet run): " + ", ".join(pending))
    return 0 if report.get("verdict") != "FAIL" else 1


if __name__ == "__main__":
    sys.exit(main())
