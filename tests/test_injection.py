#!/usr/bin/env python3
"""Phase 4: verify tweak injection in SpringBoard and in both test apps.

Injection is proven by fresh runtime markers written by the tweak itself
(init.log / service.log) after launching freshly killed test app processes.
"""
import json
import re
import sys

import phase4_common as common


def log_line_count(path):
    rc, out, _ = common.ssh_cmd("cat %s 2>/dev/null | wc -l" % path, timeout=20)
    try:
        return int(out.strip() or "0")
    except ValueError:
        return 0


def entry_pid(line):
    match = re.search(r"\|pid=(\d+)\|", line)
    return int(match.group(1)) if match else -1


def main():
    started = common.now_iso()
    checks = common.Checks()
    notes = []

    version = common.get_plugin_version()
    checks.check("installed plugin version known", version != "unknown", version)

    resp, health = common.http_health()
    health_ok = (
        resp.status_code == 200 and isinstance(health, dict)
        and health.get("status") == "ok" and health.get("bundle_id") == "com.apple.springboard"
    )
    checks.check("HTTP /health served by SpringBoard", health_ok, str(health)[:180])
    checks.check("HTTP health version matches installed plugin",
                 isinstance(health, dict) and health.get("version") == version,
                 "health=%s installed=%s" % ((health or {}).get("version"), version))

    rc, last_init_raw, _ = common.ssh_cmd("cat %s/last_init.json 2>/dev/null || true" % common.DATA_DIR)
    last_init = {}
    try:
        last_init = json.loads(last_init_raw)
    except Exception:  # noqa: BLE001
        pass
    checks.check("last_init.json written by SpringBoard at current version",
                 last_init.get("bundle_id") == "com.apple.springboard" and last_init.get("version") == version,
                 last_init_raw[:200])

    init_before = log_line_count(common.DATA_DIR + "/init.log")

    common.kill_test_apps()
    rc_a, out_a, err_a = common.launch_app(common.TESTAPP_A, wait=2.6)
    checks.check("uiopen launches test app A", rc_a == 0, (out_a or err_a)[:160])
    rc_b, out_b, err_b = common.launch_app(common.TESTAPP_B, wait=2.6)
    checks.check("uiopen launches test app B", rc_b == 0, (out_b or err_b)[:160])

    rc, init_all, _ = common.ssh_cmd("cat %s/init.log 2>/dev/null || true" % common.DATA_DIR)
    new_init = init_all.splitlines()[init_before:]
    entries_a = [l for l in new_init if ("bundle=%s" % common.TESTAPP_A) in l and "stage=initialized" in l]
    entries_b = [l for l in new_init if ("bundle=%s" % common.TESTAPP_B) in l and "stage=initialized" in l]
    checks.check("test app A wrote fresh init.log entry", bool(entries_a), "new_entries=%d" % len(new_init))
    checks.check("test app A init version matches installed plugin",
                 bool(entries_a) and ("|version=%s" % version) in entries_a[-1],
                 entries_a[-1][:200] if entries_a else "no entry")
    checks.check("test app B wrote fresh init.log entry", bool(entries_b), "new_entries=%d" % len(new_init))
    checks.check("test app B init version matches installed plugin",
                 bool(entries_b) and ("|version=%s" % version) in entries_b[-1],
                 entries_b[-1][:200] if entries_b else "no entry")

    rc, service_all, _ = common.ssh_cmd("cat %s/service.log 2>/dev/null || true" % common.DATA_DIR, timeout=45)
    service_lines = service_all.splitlines()
    capture_a = [l for l in service_lines if "touch capture installed bundle=%s" % common.TESTAPP_A in l]
    capture_b = [l for l in service_lines if "touch capture installed bundle=%s" % common.TESTAPP_B in l]
    checks.check("test app A installed touch capture swizzle (service.log)", bool(capture_a),
                 capture_a[-1][-200:] if capture_a else "no entry")
    checks.check("test app B installed touch capture swizzle (service.log)", bool(capture_b),
                 capture_b[-1][-200:] if capture_b else "no entry")

    pid_a = entry_pid(entries_a[-1]) if entries_a else -1
    pid_b = entry_pid(entries_b[-1]) if entries_b else -1
    rc, ps_out, _ = common.ssh_cmd("ps ax -o pid,comm | grep -iE 'RecorderTestA|RecorderTestB' | grep -v grep || true")
    checks.check("test app B process alive with pid from init.log",
                 pid_b > 0 and any(line.strip().startswith(str(pid_b) + " ") and "RecorderTestB" in line
                                   for line in ps_out.splitlines()),
                 "pid=%s ps=%s" % (pid_b, ps_out.replace("\n", " | ")[:200]))
    checks.check("test app A process alive with pid from init.log",
                 pid_a > 0 and any(line.strip().startswith(str(pid_a) + " ") and "RecorderTestA" in line
                                   for line in ps_out.splitlines()),
                 "pid=%s ps=%s" % (pid_a, ps_out.replace("\n", " | ")[:200]))

    notes.append("init.log test app entries: %d; service.log swizzle entries: A=%d B=%d" % (
        len(new_init), len(capture_a), len(capture_b)))
    failed = common.record_result(
        "injection", checks, started_at=started, notes=notes,
        extra={"version": version, "pid_a": pid_a, "pid_b": pid_b,
               "init_entries": {"a": entries_a[-1] if entries_a else "", "b": entries_b[-1] if entries_b else ""}},
    )
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        common.record_error("injection", "%s: %s" % (type(exc).__name__, exc))
        print("FAIL - unexpected error: %s: %s" % (type(exc).__name__, exc))
        sys.exit(1)
