#!/usr/bin/env python3
"""Phase 4: verify installed DEB files, versions and test app registration."""
import json
import plistlib
import sys
from pathlib import Path

import phase4_common as common


def read_local_version(path):
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("Version:"):
            return line.split(":", 1)[1].strip()
    return ""


def dpkg_status(pkg):
    rc, out, _ = common.ssh_cmd("dpkg -s %s 2>&1" % pkg)
    fields = {}
    for line in out.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
    return rc, fields, out


def read_app_plist(app_path):
    rc, out, _ = common.ssh_cmd("cat %s/Info.plist" % app_path)
    if rc != 0 or not out:
        return None, out
    try:
        return plistlib.loads(out.encode("utf-8")), ""
    except Exception as exc:  # noqa: BLE001
        return None, "%s: %s" % (type(exc).__name__, exc)


def main():
    started = common.now_iso()
    checks = common.Checks()

    repo_version = read_local_version(common.ROOT / "control")
    testapps_version = read_local_version(common.ROOT / "TestApps" / "control")
    build = common.find_latest_build_info()
    expected_version = repo_version
    if build and build.get("version"):
        expected_version = build["version"]
        checks.check("local build-info version matches repository control",
                     build["version"] == repo_version,
                     "build=%s control=%s" % (build["version"], repo_version))

    # --- main tweak package ---
    rc, fields, raw = dpkg_status(common.PKG)
    checks.check("dpkg: com.hexy.iosrecorder installed",
                 rc == 0 and fields.get("Status") == "install ok installed",
                 fields.get("Status", raw[:160]))
    checks.check("dpkg: IOSRecorder version matches expected build",
                 fields.get("Version") == expected_version,
                 "installed=%s expected=%s" % (fields.get("Version"), expected_version))
    checks.check("dpkg: architecture iphoneos-arm64",
                 fields.get("Architecture") == "iphoneos-arm64",
                 str(fields.get("Architecture")))

    rc, out, _ = common.ssh_cmd(
        "for f in /var/jb/usr/lib/TweakInject/IOSRecorder.dylib /var/jb/usr/lib/TweakInject/IOSRecorder.plist; "
        "do if [ -s \"$f\" ]; then echo \"OK $f $(wc -c < \"$f\")\"; else echo \"MISSING $f\"; fi; done")
    checks.check("tweak dylib and plist present in rootless TweakInject path",
                 "OK /var/jb/usr/lib/TweakInject/IOSRecorder.dylib" in out
                 and "OK /var/jb/usr/lib/TweakInject/IOSRecorder.plist" in out,
                 out.replace("\n", " | "))

    rc, plist_text, _ = common.ssh_cmd("cat /var/jb/usr/lib/TweakInject/IOSRecorder.plist")
    checks.check("injection filter includes SpringBoard and both test apps",
                 all(b in plist_text for b in ("com.apple.springboard", common.TESTAPP_A, common.TESTAPP_B)),
                 plist_text[:220])

    # --- test apps package ---
    rc, fields, raw = dpkg_status(common.TESTAPPS_PKG)
    checks.check("dpkg: com.hexy.iosrecorder.testapps installed",
                 rc == 0 and fields.get("Status") == "install ok installed",
                 "%s %s" % (fields.get("Status"), fields.get("Version")))
    checks.check("dpkg: test apps version matches expected build",
                 fields.get("Version") == testapps_version,
                 "installed=%s expected=%s" % (fields.get("Version"), testapps_version))

    for label, app_path, exe_name, bundle in (
        ("A", common.APP_A_PATH, common.TESTAPP_A_NAME, common.TESTAPP_A),
        ("B", common.APP_B_PATH, common.TESTAPP_B_NAME, common.TESTAPP_B),
    ):
        rc, out, _ = common.ssh_cmd(
            "test -x %s/%s && test -s %s/Info.plist && echo OK || echo MISSING" % (app_path, exe_name, app_path))
        checks.check("test app %s bundle files present and executable" % label, rc == 0 and "OK" in out, out)

        plist, err = read_app_plist(app_path)
        if plist is None:
            checks.check("test app %s Info.plist parses" % label, False, err)
            checks.check("test app %s CFBundleIdentifier" % label, False, "no plist")
            checks.check("test app %s CFBundleExecutable" % label, False, "no plist")
        else:
            checks.check("test app %s Info.plist parses" % label, True, "%d keys" % len(plist))
            checks.check("test app %s CFBundleIdentifier == %s" % (label, bundle),
                         plist.get("CFBundleIdentifier") == bundle, str(plist.get("CFBundleIdentifier")))
            checks.check("test app %s CFBundleExecutable == %s" % (label, exe_name),
                         plist.get("CFBundleExecutable") == exe_name, str(plist.get("CFBundleExecutable")))

    # --- registration with uicache / SpringBoard ---
    rc, out, _ = common.ssh_cmd("uicache -l 2>/dev/null | grep -E 'com\\.hexy\\.recorder\\.testapp\\.' || true")
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    checks.check("uicache lists test app A",
                 any(common.TESTAPP_A in line and "RecorderTestA.app" in line for line in lines),
                 out.replace("\n", " | ") or "not listed")
    checks.check("uicache lists test app B",
                 any(common.TESTAPP_B in line and "RecorderTestB.app" in line for line in lines),
                 out.replace("\n", " | ") or "not listed")

    failed = common.record_result(
        "installation", checks, started_at=started,
        extra={"repo_version": repo_version, "testapps_version": testapps_version,
               "build_info": build or {}, "uicache_lines": lines},
    )
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        common.record_error("installation", "%s: %s" % (type(exc).__name__, exc))
        print("FAIL - unexpected error: %s: %s" % (type(exc).__name__, exc))
        sys.exit(1)
