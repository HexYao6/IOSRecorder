#!/usr/bin/env python3
"""Phase 4: long recording stability test.

Flow:
  python tests/test_long_recording.py start [--duration 120] [--min-events 10]
  python tests/test_long_recording.py finish
  python tests/test_long_recording.py abort
"""
import argparse
import sys
import time

import phase4_common as common

TEST_ID = "long_recording"
STATE_NAME = "long_recording"


def testapp_ipc_reject_count():
    """Counts IPC rejections logged for the test apps only.

    "IPC action not accepted ... bundle=com.apple.springboard" lines are the
    expected duplicate drops of SpringBoard's copy of an app touch (dedup
    keeps the foreground app copy), so they are not errors.
    """
    cmd = (
        "grep 'IPC action not accepted' %s/service.log 2>/dev/null "
        "| grep -c 'bundle=com.hexy.recorder.testapp' || true"
    ) % common.DATA_DIR
    rc, out, _ = common.ssh_cmd(cmd, timeout=30)
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    try:
        return int(lines[-1]) if lines else 0
    except ValueError:
        return 0


def springboard_duplicate_drop_count():
    cmd = (
        "grep 'IPC action not accepted' %s/service.log 2>/dev/null "
        "| grep -c 'bundle=com.apple.springboard' || true"
    ) % common.DATA_DIR
    rc, out, _ = common.ssh_cmd(cmd, timeout=30)
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    try:
        return int(lines[-1]) if lines else 0
    except ValueError:
        return 0


def cmd_start(args):
    started = common.now_iso()
    if not (common.tcp_open(2222) and common.tcp_open(18080)):
        checks = common.Checks()
        checks.check("iproxy ports 2222/18080 reachable", False, "start scripts/start_proxy.ps1 first")
        common.record_result(TEST_ID, checks, started_at=started)
        return 1
    if args.duration < 30 or args.min_events < 1:
        print("FAIL - duration must be >= 30s and min-events >= 1")
        return 1

    common.http_stop()
    common.kill_test_apps()
    rc, out, err = common.launch_app(common.TESTAPP_A, wait=2.4)
    if rc != 0:
        print("FAIL - could not launch test app A: %s %s" % (out, err))
        return 1

    entries = common.read_local_log()
    baseline = len(entries)
    ipc_errors_baseline = testapp_ipc_reject_count()
    sb_drops_baseline = springboard_duplicate_drop_count()
    resp, payload = common.http_start()
    if resp.status_code != 200 or not isinstance(payload, dict):
        print("FAIL - POST /record/start -> %s %s" % (resp.status_code, payload))
        return 1

    common.save_state(STATE_NAME, {
        "session_id": payload["session_id"],
        "baseline": baseline,
        "duration": args.duration,
        "min_events": args.min_events,
        "started_at": started,
        "started_epoch": time.time(),
        "ipc_errors_baseline": ipc_errors_baseline,
        "sb_drops_baseline": sb_drops_baseline,
        "app": common.TESTAPP_A,
    })
    print("READY session=%s app=%s duration=%ds min_events=%d baseline=%d" % (
        payload["session_id"], common.TESTAPP_A, args.duration, args.min_events, baseline))
    print("录制将持续 %d 秒。请在 RecorderTestA 的【点击区域 TAP】内陆续点击至少 %d 次（间隔随意，每次轻点即抬起；" % (
        args.duration, args.min_events))
    print("不要点上方按钮），完成后运行: python tests/test_long_recording.py finish")
    return 0


def cmd_finish(args):
    state = common.load_state(STATE_NAME)
    if state is None:
        print("FAIL - no long_recording state found; run 'python tests/test_long_recording.py start' first")
        return 1

    started = state["started_at"]
    checks = common.Checks()

    elapsed = time.time() - state["started_epoch"]
    remaining = state["duration"] - elapsed
    if remaining > 0:
        print("WAITING %.1fs so the recording reaches the requested %ds ..." % (remaining, state["duration"]))
        sys.stdout.flush()
        time.sleep(remaining + 1.0)

    entries_before_stop = common.read_local_log()
    local_before_stop = common.local_gestures(entries_before_stop[state["baseline"]:], bundle=state["app"], zone="tap", type_="click")

    resp_status, status_payload = common.http_status()
    checks.check("GET /record/status while recording reports active session and matching action_count",
                 resp_status.status_code == 200 and isinstance(status_payload, dict)
                 and status_payload.get("recording") is True
                 and status_payload.get("session_id") == state["session_id"]
                 and status_payload.get("action_count") == len(local_before_stop),
                 "status=%s" % str(status_payload)[:220])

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

    export_path = common.save_json_log("long-recording-export.json", doc)
    entries = common.read_local_log()
    local = common.local_gestures(entries[state["baseline"]:], bundle=state["app"], zone="tap", type_="click")
    actions = doc.get("actions") if isinstance(doc.get("actions"), list) else []

    checks.check("recording lasted at least %ds" % state["duration"],
                 (stop_epoch - state["started_epoch"]) >= state["duration"],
                 "observed=%.1fs" % (stop_epoch - state["started_epoch"]))
    checks.check("local UIKit log recorded at least %d clicks during the session" % state["min_events"],
                 len(local) >= state["min_events"],
                 "local=%d new_local_entries=%d" % (len(local), len(entries) - state["baseline"]))
    checks.check("export session_id matches recording start",
                 doc.get("session_id") == state["session_id"],
                 "export=%s expected=%s" % (doc.get("session_id"), state["session_id"]))
    schema_errors = common.validate_json.validate_document(doc)
    checks.check("export passes recording.schema.json", not schema_errors, str(schema_errors[:3]))
    checks.check("export contains every local click from test app A and nothing else",
                 len(actions) == len(local) and len(actions) >= state["min_events"]
                 and all(a.get("type") == "click" and a.get("bundle_id") == state["app"] for a in actions),
                 "actions=%d local=%d summary=%s" % (len(actions), len(local), common.summarize_actions(actions)))

    match = common.match_actions_to_local(actions, local)
    checks.check("exported clicks match real UIKit touches 1:1",
                 len(match["pairs"]) == len(actions) and not match["unmatched_actions"] and not match["unmatched_local"],
                 "matched=%d unmatched_actions=%d unmatched_local=%d" % (
                     len(match["pairs"]), len(match["unmatched_actions"]), len(match["unmatched_local"])))
    checks.check("coordinate error vs local UIKit <= %.3f" % common.TOL_XY,
                 bool(match["pairs"]) and match["max_dxy"] <= common.TOL_XY,
                 "max_dxy=%.5f" % match["max_dxy"])
    checks.check("timestamp error vs local UIKit <= %.2fs" % common.TOL_TS,
                 bool(match["pairs"]) and match["max_dt"] <= common.TOL_TS,
                 "max_dt=%.4fs" % match["max_dt"])

    zones = common.expected_zones()
    checks.check("all click coordinates inside TAP zone",
                 bool(actions) and all(common.point_in_rect(a.get("x", -1), a.get("y", -1), zones["tap"]) for a in actions),
                 "out_of_zone=%d" % sum(1 for a in actions if not common.point_in_rect(a.get("x", -1), a.get("y", -1), zones["tap"])))
    timestamps = [float(a.get("timestamp", 0.0)) for a in actions]
    checks.check("action timestamps ascending",
                 len(timestamps) > 0 and all(timestamps[i] <= timestamps[i + 1] for i in range(len(timestamps) - 1)),
                 "first=%.3f last=%.3f count=%d" % (
                     timestamps[0] if timestamps else -1, timestamps[-1] if timestamps else -1, len(timestamps)))
    checks.check("action timestamps inside recording window",
                 bool(timestamps) and all((state["started_epoch"] - 2.0) <= t <= (stop_epoch + 2.0) for t in timestamps),
                 "start=%.3f stop=%.3f" % (state["started_epoch"], stop_epoch))
    event_ids = [a.get("event_id") for a in actions]
    touch_ids = [a.get("touch_id") for a in actions]
    checks.check("event_id and touch_id unique and non-empty",
                 bool(actions) and all(event_ids) and len(set(event_ids)) == len(event_ids)
                 and all(touch_ids) and len(set(touch_ids)) == len(touch_ids),
                 "events=%d unique_events=%d unique_touches=%d" % (len(event_ids), len(set(event_ids)), len(set(touch_ids))))

    local_pids = sorted({item["pid"] for item in local})
    action_pids = sorted({a.get("process_id") for a in actions})
    checks.check("process_id matches test app A pid from local log",
                 bool(local_pids) and all(pid in local_pids for pid in action_pids),
                 "local_pids=%s action_pids=%s" % (local_pids, action_pids))

    ipc_errors_after = testapp_ipc_reject_count()
    sb_drops_after = springboard_duplicate_drop_count()
    checks.check("no IPC rejections for the test app in service.log during the session",
                 ipc_errors_after <= state["ipc_errors_baseline"],
                 "testapp_rejections before=%d after=%d (SpringBoard duplicate drops: %d -> %d)" % (
                     state["ipc_errors_baseline"], ipc_errors_after,
                     state.get("sb_drops_baseline", 0), sb_drops_after))

    failed = common.record_result(
        TEST_ID, checks,
        logs=[export_path],
        started_at=started,
        extra={
            "session_id": state["session_id"],
            "requested_duration": state["duration"],
            "observed_duration": round(stop_epoch - state["started_epoch"], 1),
            "min_events": state["min_events"],
            "exported_actions": len(actions),
            "local_events": len(local),
            "max_dt": round(match["max_dt"], 5),
            "max_dxy": round(match["max_dxy"], 5),
            "ipc_rejections_testapp": {"before": state["ipc_errors_baseline"], "after": ipc_errors_after},
            "springboard_duplicate_drops": {
                "before": state.get("sb_drops_baseline", 0), "after": sb_drops_after,
                "note": "expected dedup drops of SpringBoard copies of app touches",
            },
        },
    )
    common.clear_state(STATE_NAME)
    return 1 if failed else 0


def cmd_abort(args):
    common.http_stop()
    common.clear_state(STATE_NAME)
    print("ABORTED long_recording test state cleared")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_start = sub.add_parser("start")
    p_start.add_argument("--duration", type=int, default=120)
    p_start.add_argument("--min-events", type=int, default=10)
    sub.add_parser("finish")
    sub.add_parser("abort")
    args = parser.parse_args()
    if args.command == "start":
        return cmd_start(args)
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
