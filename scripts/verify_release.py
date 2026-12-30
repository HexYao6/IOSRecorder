#!/usr/bin/env python3
"""Validates every input of the release workflow before publishing.

Chain of trust enforced here:
  1. The build run id passed by the maintainer was resolved by the workflow to
     a successful build.yml run; its head SHA is passed as --build-commit.
  2. The downloaded artifact must contain a DEB whose SHA256 matches
     SHA256SUMS, build-info.json and the device test report.
  3. release/<version>/device-test-report.json (committed on main, which only
     maintainers can push to) must be a PASS report produced for exactly this
     commit, build run, version, DEB name and DEB SHA256, with all required
     device tests present and passing.
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

REQUIRED_TESTS = [
    "device_connection",
    "installation",
    "injection",
    "http_health",
    "record_start",
    "export",
    "click",
    "swipe",
    "long_press",
    "cross_app",
    "abnormal_exit",
    "long_recording",
    "http_automation",
]


def fail(message):
    print("RELEASE_CHECK_FAILED: " + message)
    sys.exit(1)


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--build-commit", required=True)
    parser.add_argument("--artifact-dir", required=True)
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--report", required=True)
    args = parser.parse_args()

    repo_root = Path(args.repo_root)
    artifact_dir = Path(args.artifact_dir)

    # --- repository control version must equal the requested release version
    control_path = repo_root / "control"
    control_version = ""
    for line in control_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("Version:"):
            control_version = line.split(":", 1)[1].strip()
            break
    if control_version != args.version:
        fail("control Version=%s does not match requested version=%s" % (control_version, args.version))

    # --- artifact contents
    debs = sorted(artifact_dir.rglob("IOSRecorder_*_iphoneos-arm64.deb"))
    if len(debs) != 1:
        fail("expected exactly one IOSRecorder deb in artifact, found %d" % len(debs))
    deb = debs[0]
    deb_sha = sha256_file(deb)

    sha_files = sorted(artifact_dir.rglob("SHA256SUMS"))
    if not sha_files:
        fail("SHA256SUMS missing in artifact")
    listed = None
    for line in sha_files[0].read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].lstrip("*") == deb.name:
            listed = parts[0].lower()
    if listed != deb_sha:
        fail("SHA256SUMS mismatch for %s (listed=%s actual=%s)" % (deb.name, listed, deb_sha))

    info_files = sorted(artifact_dir.rglob("build-info.json"))
    if not info_files:
        fail("build-info.json missing in artifact")
    build_info = json.loads(info_files[0].read_text(encoding="utf-8"))
    if build_info.get("project") != "IOSRecorder":
        fail("build-info project mismatch: %r" % build_info.get("project"))
    if str(build_info.get("run_id")) != str(args.run_id):
        fail("build-info run_id=%r does not match run id %s" % (build_info.get("run_id"), args.run_id))
    if build_info.get("commit") != args.build_commit:
        fail("build-info commit=%r does not match build run head SHA %s" % (build_info.get("commit"), args.build_commit))
    if build_info.get("version") != args.version:
        fail("build-info version=%r does not match release version %s" % (build_info.get("version"), args.version))
    if build_info.get("artifact") != deb.name:
        fail("build-info artifact=%r does not match deb name %s" % (build_info.get("artifact"), deb.name))
    if build_info.get("artifact_sha256") != deb_sha:
        fail("build-info artifact_sha256 does not match deb SHA256")
    if build_info.get("architecture") != "iphoneos-arm64":
        fail("build-info architecture=%r" % build_info.get("architecture"))
    test_apps = build_info.get("test_apps") or {}
    if test_apps.get("package") != "com.hexy.iosrecorder.testapps" or not test_apps.get("version"):
        fail("build-info test_apps section incomplete: %r" % (test_apps,))

    # --- device test report bound to this exact build
    report_path = Path(args.report)
    if not report_path.is_absolute():
        report_path = repo_root / report_path
    if not report_path.exists():
        fail("device test report missing: %s (device tests are mandatory before release)" % report_path)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if report.get("verdict") != "PASS":
        fail("device test report verdict=%r is not PASS" % report.get("verdict"))

    plugin = report.get("plugin") or {}
    checks = [
        ("plugin.package", plugin.get("package"), "com.hexy.iosrecorder"),
        ("plugin.version", plugin.get("version"), args.version),
        ("plugin.build_commit", plugin.get("build_commit"), args.build_commit),
        ("plugin.build_run_id", str(plugin.get("build_run_id")), str(args.run_id)),
        ("plugin.artifact", plugin.get("artifact"), deb.name),
        ("plugin.artifact_sha256", plugin.get("artifact_sha256"), deb_sha),
        ("plugin.test_apps_version", plugin.get("test_apps_version"), test_apps.get("version")),
    ]
    for name, actual, expected in checks:
        if actual != expected:
            fail("device test report %s=%r does not match expected %r" % (name, actual, expected))

    summary = report.get("summary") or {}
    if summary.get("tests_failed") != 0 or summary.get("checks_failed") != 0:
        fail("device test report has failures: %r" % summary)
    if summary.get("pending_tests"):
        fail("device test report has pending tests: %r" % summary.get("pending_tests"))

    tests = {t.get("id"): t for t in report.get("tests") or []}
    for test_id in REQUIRED_TESTS:
        test = tests.get(test_id)
        if not test:
            fail("required device test missing from report: %s" % test_id)
        if test.get("status") != "passed" or test.get("checks_failed", 1) != 0 or test.get("checks_total", 0) <= 0:
            fail("required device test not passed: %s (%r)" % (test_id, {
                "status": test.get("status"), "checks_total": test.get("checks_total"),
                "checks_failed": test.get("checks_failed")}))

    device = report.get("device") or {}
    if not device.get("ios_version") or device.get("ios_version") == "unknown":
        fail("device info missing in report")

    print("RELEASE_CHECK_OK version=%s deb=%s sha256=%s commit=%s run_id=%s tests=%d checks=%d/%d" % (
        args.version, deb.name, deb_sha, args.build_commit, args.run_id,
        summary.get("tests_total", len(tests)), summary.get("checks_passed", 0), summary.get("checks_total", 0)))
    print("VERIFIED_DEB=" + str(deb.resolve()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
