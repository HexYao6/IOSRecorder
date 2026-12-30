#!/usr/bin/env python3
"""Phase 4: abnormal exit test - kill the recorded app while recording.

Flow:
  python tests/test_abnormal_exit.py start      (tap once in RecorderTestA)
  python tests/test_abnormal_exit.py relaunch   (kill -9 RecorderTestA, relaunch, tap once)
  python tests/test_abnormal_exit.py finish
  python tests/test_abnormal_exit.py abort
"""
import argparse
import sys
import time

import phase4_common as common

TEST_ID = "abnormal_exit"
STATE_NAME = "abnormal_exit"


def cmd_start(args):
    started = common.now_iso()
    if not (common.tcp_open(2222) and common.tcp_open(18080)):
        checks = common.Checks()
        checks.check("iproxy ports 2222/18080 reachable", False, "start scripts/start_proxy.ps1 first")
        common.record_result(TEST_ID, checks, started_at=started)
        return 1

    common.http_stop()
    common.kill_test_apps()
    rc, out, err = common.launch_app(common.TESTAPP_A, wait=2.4)
    if rc != 0:
        print("FAIL - could not launch test app A: %s %s" % (out, err))
        return 1

    entries = common.read_local_log()
    baseline = len(entries)
    resp, payload = common.http_start()
    if resp.status_code != 200 or not isinstance(payload, dict):
        print("FAIL - POST /record/start -> %s %s" % (resp.status_code, payload))
        return 1

    common.save_state(STATE_NAME, {
        "session_id": payload["session_id"],
        "baseline": baseline,
        "phase": "a",
        "started_at": started,
        "started_epoch": time.time(),
        "app": common.TESTAPP_A,
    })
    print("READY session=%s app=%s baseline=%d" % (payload["session_id"], common.TESTAPP_A, baseline))
    print("录制进行中。请在 RecorderTestA 的【点击区域 TAP】内点击 1 次，完成后运行:")
    print("  python tests/test_abnormal_exit.py relaunch")
    return 0


def cmd_relaunch(args):
    state = common.load_state(STATE_NAME)
    if state is None:
        print("FAIL - no abnormal_exit state found; run 'python tests/test_abnormal_exit.py start' first")
        return 1
    if state.get("phase") != "a":
        print("FAIL - abnormal_exit state is in phase %s, expected phase a" % state.get("phase"))
        return 1

    entries = common.read_local_log()
    new_entries = entries[state["baseline"]:]
    local_a = common.local_gestures(new_entries, bundle=common.TESTAPP_A, zone="tap", type_="click")
    if len(local_a) != 1:
        print("FAIL - test app A local log has %d tap clicks (expected 1); recording still active." % len(local_a))
        print("请修正后重试 relaunch，或运行 abort 后重新开始")
        return 1

    old_pid = local_a[0]["pid"]
    kill_epoch = time.time()
    common.ssh_cmd("killall -9 %s 2>/dev/null; true" % common.TESTAPP_A_NAME)
    time.sleep(0.9)

    rc, ps_after_kill, _ = common.ssh_cmd("ps ax -o pid,comm | grep -iE 'RecorderTestA' | grep -v grep || true")
    killed_ok = str(old_pid) not in [line.split()[0] for line in ps_after_kill.splitlines() if line.strip()]

    resp, status = common.http_status()
    survived_kill = (
        resp.status_code == 200 and isinstance(status, dict)
        and status.get("recording") is True and status.get("session_id") == state["session_id"]
    )

    version = common.get_plugin_version()
    init_before = 0
    rc, out, _ = common.ssh_cmd("cat %s/init.log 2>/dev/null | wc -l" % common.DATA_DIR)
    try:
        init_before = int(out.strip() or "0")
    except ValueError:
        init_before = 0
    rc, svc_before_out, _ = common.ssh_cmd("cat %s/service.log 2>/dev/null | wc -l" % common.DATA_DIR, timeout=45)
    try:
        svc_before = int(svc_before_out.strip() or "0")
    except ValueError:
        svc_before = 0

    rc, out, err = common.launch_app(common.TESTAPP_A, wait=2.8)
    if rc != 0:
        print("FAIL - could not relaunch test app A: %s %s" % (out, err))
        return 1

    rc, init_all, _ = common.ssh_cmd("cat %s/init.log 2>/dev/null || true" % common.DATA_DIR)
    fresh_init = init_all.splitlines()[init_before:]
    entries_a = [l for l in fresh_init if ("bundle=%s" % common.TESTAPP_A) in l and "stage=initialized" in l]
    new_pid = -1
    if entries_a:
        try:
            new_pid = int(entries_a[-1].split("|pid=")[1].split("|")[0])
        except (IndexError, ValueError):
            new_pid = -1

    rc, service_all, _ = common.ssh_cmd("cat %s/service.log 2>/dev/null || true" % common.DATA_DIR, timeout=45)
    fresh_svc = service_all.splitlines()[svc_before:]
    swizzle_ok = any(
        ("touch capture installed bundle=%s pid=%d" % (common.TESTAPP_A, new_pid)) in line
        for line in fresh_svc
    )

    resp2, status2 = common.http_status()
    still_recording = (
        resp2.status_code == 200 and isinstance(status2, dict)
        and status2.get("recording") is True and status2.get("session_id") == state["session_id"]
    )

    state.update({
        "phase": "b",
        "old_pid": old_pid,
        "new_pid": new_pid,
        "kill_epoch": kill_epoch,
        "killed_ok": bool(killed_ok),
        "survived_kill": bool(survived_kill),
        "still_recording_after_relaunch": bool(still_recording),
        "reinjected_ok": bool(entries_a) and new_pid > 0 and new_pid != old_pid
                         and ("|version=%s" % version) in entries_a[-1] and swizzle_ok,
        "relaunch_init_entry": entries_a[-1] if entries_a else "",
        "relaunch_swizzle_ok": bool(swizzle_ok),
    })
    common.save_state(STATE_NAME, state)

    print("RELAUNCHED old_pid=%d new_pid=%d killed_ok=%s survived_kill=%s reinjected_ok=%s" % (
        old_pid, new_pid, killed_ok, survived_kill, state["reinjected_ok"]))
    print("录制仍在进行。请在重新打开的 RecorderTestA 的【点击区域 TAP】内再点击 1 次，完成后运行:")
    print("  python tests/test_abnormal_exit.py finish")
    return 0


def cmd_finish(args):
    state = common.load_state(STATE_NAME)
    if state is None:
        print("FAIL - no abnormal_exit state found; run 'python tests/test_abnormal_exit.py start' first")
        return 1
    if state.get("phase") != "b":
        print("FAIL - abnormal_exit state is in phase %s, expected phase b" % state.get("phase"))
        return 1

    started = state["started_at"]
    checks = common.Checks()
    time.sleep(0.3)
    stop_epoch = time.time()

    resp, stop_payload = common.http_stop()
    checks.check("POST /record/stop -> 200 stopped",
                 resp.status_code == 200 and isinstance(stop_payload, dict) and stop_payload.get("status") == "stopped",
                 "status=%s body=%s" % (resp.status_code, stop_payload))

    resp, doc = common.http_export()
    export_ok = resp.status_code == 200 and isinstance(doc, dict)
    checks.check("GET /record/export -> 200 JSON document", export_ok, "status=%s" % resp.status_code)
    if not export_ok:
        common.record_result(TEST_ID, checks, started_at=started)
        common.clear_state(STATE_NAME)
        return 1

    export_path = common.save_json_log("abnormal-exit-export.json", doc)
    rc, init_log_text, _ = common.ssh_cmd("cat %s/init.log 2>/dev/null || true" % common.DATA_DIR)
    init_log_path = common.LOGS_DIR / "abnormal-exit-init.log"
    init_log_path.write_text(init_log_text, encoding="utf-8")

    entries = common.read_local_log()
    new_entries = entries[state["baseline"]:]
    local = common.local_gestures(new_entries, bundle=state["app"], zone="tap", type_="click")
    local_pids = sorted({item["pid"] for item in local})
    actions = doc.get("actions") if isinstance(doc.get("actions"), list) else []

    checks.check("export session_id matches recording start",
                 doc.get("session_id") == state["session_id"],
                 "export=%s expected=%s" % (doc.get("session_id"), state["session_id"]))
    schema_errors = common.validate_json.validate_document(doc)
    checks.check("export passes recording.schema.json", not schema_errors, str(schema_errors[:3]))

    checks.check("app process was killed (-9) mid-recording", state.get("killed_ok"),
                 "old_pid=%s" % state.get("old_pid"))
    checks.check("recording stayed active after app kill", state.get("survived_kill"),
                 "HTTP status check during relaunch")
    checks.check("relaunched app was re-injected with new pid",
                 state.get("reinjected_ok"),
                 "old_pid=%s new_pid=%s init=%s" % (
                     state.get("old_pid"), state.get("new_pid"), state.get("relaunch_init_entry", "")[:140]))
    checks.check("recording still active after relaunch",
                 state.get("still_recording_after_relaunch"), "HTTP status check before second tap")

    checks.check("local UIKit log recorded 2 clicks from 2 distinct pids",
                 len(local) == 2 and len(local_pids) == 2
                 and state.get("old_pid") in local_pids and state.get("new_pid") in local_pids,
                 "local=%d pids=%s expected={%s,%s}" % (
                     len(local), local_pids, state.get("old_pid"), state.get("new_pid")))
    checks.check("export contains exactly 2 clicks from test app A",
                 len(actions) == 2 and all(a.get("type") == "click" and a.get("bundle_id") == state["app"] for a in actions),
                 "actions=%s" % common.summarize_actions(actions))

    action_pids = sorted({a.get("process_id") for a in actions})
    checks.check("export process ids are the two app pids (old + new)",
                 action_pids == sorted([state.get("old_pid"), state.get("new_pid")]),
                 "action_pids=%s expected=%s" % (action_pids, sorted([state.get("old_pid"), state.get("new_pid")])))

    match = common.match_actions_to_local(actions, local)
    checks.check("exported clicks match real UIKit touches 1:1 across restart",
                 len(match["pairs"]) == 2 and not match["unmatched_actions"] and not match["unmatched_local"],
                 "matched=%d unmatched_actions=%d unmatched_local=%d" % (
                     len(match["pairs"]), len(match["unmatched_actions"]), len(match["unmatched_local"])))
    checks.check("coordinate error vs local UIKit <= %.3f" % common.TOL_XY,
                 bool(match["pairs"]) and match["max_dxy"] <= common.TOL_XY,
                 "max_dxy=%.5f" % match["max_dxy"])
    checks.check("timestamp error vs local UIKit <= %.2fs" % common.TOL_TS,
                 bool(match["pairs"]) and match["max_dt"] <= common.TOL_TS,
                 "max_dt=%.4fs" % match["max_dt"])

    kill_epoch = float(state.get("kill_epoch", 0.0))
    timestamps = [float(a.get("timestamp", 0.0)) for a in actions]
    checks.check("first click before kill, second click after relaunch",
                 len(timestamps) == 2 and timestamps[0] < kill_epoch < timestamps[1]
                 and timestamps[0] <= timestamps[1],
                 "t0=%.3f kill=%.3f t1=%.3f" % (
                     timestamps[0] if timestamps else -1, kill_epoch, timestamps[1] if len(timestamps) > 1 else -1))
    checks.check("action timestamps inside recording window",
                 bool(timestamps) and all((state["started_epoch"] - 2.0) <= t <= (stop_epoch + 2.0) for t in timestamps),
                 "start=%.3f stop=%.3f" % (state["started_epoch"], stop_epoch))

    zones = common.expected_zones()
    checks.check("all click coordinates inside TAP zone",
                 bool(actions) and all(common.point_in_rect(a.get("x", -1), a.get("y", -1), zones["tap"]) for a in actions),
                 str([(round(a.get("x", -1), 4), round(a.get("y", -1), 4)) for a in actions]))
    event_ids = [a.get("event_id") for a in actions]
    checks.check("event_id unique and non-empty",
                 len(event_ids) == 2 and all(event_ids) and len(set(event_ids)) == len(event_ids),
                 str(event_ids))

    failed = common.record_result(
        TEST_ID, checks,
        logs=[export_path, common.rel(init_log_path)],
        started_at=started,
        extra={
            "session_id": state["session_id"],
            "old_pid": state.get("old_pid"),
            "new_pid": state.get("new_pid"),
            "action_summary": common.summarize_actions(actions),
            "max_dt": round(match["max_dt"], 5),
            "max_dxy": round(match["max_dxy"], 5),
        },
    )
    common.clear_state(STATE_NAME)
    return 1 if failed else 0


def cmd_abort(args):
    common.http_stop()
    common.clear_state(STATE_NAME)
    print("ABORTED abnormal_exit test state cleared")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("start")
    sub.add_parser("relaunch")
    sub.add_parser("finish")
    sub.add_parser("abort")
    args = parser.parse_args()
    if args.command == "start":
        return cmd_start(args)
    if args.command == "relaunch":
        return cmd_relaunch(args)
    if args.command == "finish":
        return cmd_finish(args)
    if args.command == "abort":
        return cmd_abort(args)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        common.record_error(TEST_ID, "%s: %s" % (type(exc).__name__, exc))
        print("FAIL - unexpected error: %s: %s" % (type(exc).__name__, exc))
        sys.exit(1)
