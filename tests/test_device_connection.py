#!/usr/bin/env python3
"""Phase 4: device connection prerequisites (USB, iproxy, SSH, HTTP)."""
import sys

import phase4_common as common


def main():
    started = common.now_iso()
    checks = common.Checks()

    checks.check(
        "SSH key and known_hosts present",
        common.SSH_KEY.exists() and common.KNOWN_HOSTS.exists(),
        "key=~/.ssh/%s known_hosts=~/.ssh/%s" % (common.SSH_KEY.name, common.KNOWN_HOSTS.name),
    )

    udid = common.get_udid()
    udid_public = common.redact_udid(udid) if udid else ""
    checks.check("USB device visible (idevice_id -l)", bool(udid), udid_public or "no device returned")

    checks.check("iproxy SSH port 127.0.0.1:2222 open", common.tcp_open(2222),
                 "closed" if not common.tcp_open(2222) else "open")
    checks.check("iproxy HTTP port 127.0.0.1:18080 open", common.tcp_open(18080),
                 "closed" if not common.tcp_open(18080) else "open")

    rc, out, err = common.ssh_cmd("id")
    checks.check("SSH root login over iproxy", rc == 0 and "uid=0(root)" in out,
                 out or err)

    rc_v, out_v, _ = common.ssh_cmd("sw_vers")
    ios_version = ""
    ios_build = ""
    for line in out_v.splitlines():
        if line.startswith("ProductVersion:"):
            ios_version = line.split(":", 1)[1].strip()
        elif line.startswith("BuildVersion:"):
            ios_build = line.split(":", 1)[1].strip()
    checks.check("iOS version is 15.x", ios_version.startswith("15."),
                 "ProductVersion=%s BuildVersion=%s" % (ios_version or "?", ios_build or "?"))

    rc_m, out_m, _ = common.ssh_cmd("uname -m")
    checks.check("device model reported", rc_m == 0 and bool(out_m.strip()), out_m or "empty")

    rc_j, out_j, _ = common.ssh_cmd("test -d /var/jb && ls /var/jb/usr/bin/dpkg >/dev/null 2>&1 && echo ROOTLESS_OK")
    checks.check("rootless jailbreak layout (/var/jb + dpkg)", "ROOTLESS_OK" in out_j, out_j)

    resp, payload = common.http_health()
    checks.check(
        "HTTP /health returns 200 status ok",
        resp.status_code == 200 and isinstance(payload, dict)
        and payload.get("status") == "ok" and payload.get("service") == "IOSRecorder",
        "status=%s body=%s" % (resp.status_code, str(payload)[:160]),
    )

    failed = common.record_result("device_connection", checks, started_at=started,
                                  notes=["device id: %s" % (udid_public or "none")])
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        common.record_error("device_connection", "%s: %s" % (type(exc).__name__, exc))
        print("FAIL - unexpected error: %s: %s" % (type(exc).__name__, exc))
        sys.exit(1)
