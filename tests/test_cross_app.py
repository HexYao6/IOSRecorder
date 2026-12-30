#!/usr/bin/env python3
"""Phase 4: cross-app aggregation test (RecorderTestA -> RecorderTestB).

Three-step flow:
  python tests/test_cross_app.py start
    (tap once in RecorderTestA's TAP zone)
  python tests/test_cross_app.py switch
    (tap once in RecorderTestB's TAP zone)
  python tests/test_cross_app.py finish
  python tests/test_cross_app.py abort
"""
import argparse
import sys
import time

import phase4_common as common

TEST_ID = "cross_app"
STATE_NAME = "cross_app"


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
        "count_a": args.count_a,
        "count_b": args.count_b,
        "started_at": started,
        "started_epoch": time.time(),
    })
    print("READY session=%s app=%s baseline=%d" % (payload["session_id"], common.TESTAPP_A, baseline))
    print("录制进行中。请在 RecorderTestA 的【点击区域 TAP】内点击 %d 次，完成后运行:" % args.count_a)
    print("  python tests/test_cross_app.py switch")
    return 0


def cmd_switch(args):
    state = common.load_state(STATE_NAME)
    if state is None:
        print("FAIL - no cross_app state found; run 'python tests/test_cross_app.py start' first")
        return 1
    if state.get("phase") != "a":
        print("FAIL - cross_app state is in phase %s, expected phase a (use abort/start to restart)" % state.get("phase"))
        return 1

    entries = common.read_local_log()
    new_entries = entries[state["baseline"]:]
    local_a = common.local_gestures(new_entries, bundle=common.TESTAPP_A, zone="tap", type_="click")
    if len(local_a) != state["count_a"]:
        print("FAIL - test app A local log has %d tap clicks (expected %d); recording is still active." % (
            len(local_a), state["count_a"]))
        print("请修正后重试 switch，或运行 'python tests/test_cross_app.py abort' 后重新开始")
        return 1

    rc, out, err = common.launch_app(common.TESTAPP_B, wait=2.4)
    if rc != 0:
        print("FAIL - could not launch test app B: %s %s" % (out, err))
        return 1

    state["phase"] = "b"
    state["switch_epoch"] = time.time()
    state["a_local"] = local_a[0]
    common.save_state(STATE_NAME, state)
    print("SWITCHED session=%s -> %s (app A clicks verified: %d)" % (
        state["session_id"], common.TESTAPP_B, len(local_a)))
    print("录制仍在进行。请在 RecorderTestB 的【点击区域 TAP】内点击 %d 次，完成后运行:" % state["count_b"])
    print("  python tests/test_cross_app.py finish")
    return 0


def cmd_finish(args):
    state = common.load_state(STATE_NAME)
    if state is None:
        print("FAIL - no cross_app state found; run 'python tests/test_cross_app.py start' first")
        return 1
    if state.get("phase") != "b":
        print("FAIL - cross_app state is in phase %s, expected phase b" % state.get("phase"))
        return 1

    started = state["started_at"]
    checks = common.Checks()
    time.sleep(0.3)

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

    export_path = common.save_json_log("cross-app-export.json", doc)
    entries = common.read_local_log()
    new_entries = entries[state["baseline"]:]
    local_a = common.local_gestures(new_entries, bundle=common.TESTAPP_A, zone="tap", type_="click")
    local_b = common.local_gestures(new_entries, bundle=common.TESTAPP_B, zone="tap", type_="click")
    actions = doc.get("actions") if isinstance(doc.get("actions"), list) else []

    checks.check("export session_id matches recording start",
                 doc.get("session_id") == state["session_id"],
                 "export=%s expected=%s" % (doc.get("session_id"), state["session_id"]))
    schema_errors = common.validate_json.validate_document(doc)
    checks.check("export passes recording.schema.json", not schema_errors, str(schema_errors[:3]))

    checks.check("local UIKit log recorded clicks in both apps",
                 len(local_a) == state["count_a"] and len(local_b) == state["count_b"],
                 "local_a=%d (expected %d) local_b=%d (expected %d)" % (
                     len(local_a), state["count_a"], len(local_b), state["count_b"]))

    expected_total = state["count_a"] + state["count_b"]
    checks.check("export aggregates exactly %d clicks from both apps (no SpringBoard duplicates)" % expected_total,
                 len(actions) == expected_total
                 and all(a.get("type") == "click" for a in actions)
                 and sorted({a.get("bundle_id") for a in actions}) == sorted([common.TESTAPP_A, common.TESTAPP_B]),
                 "actions=%s" % common.summarize_actions(actions))

    a_actions = [a for a in actions if a.get("bundle_id") == common.TESTAPP_A]
    b_actions = [a for a in actions if a.get("bundle_id") == common.TESTAPP_B]
    checks.check("export contains expected click count per app",
                 len(a_actions) == state["count_a"] and len(b_actions) == state["count_b"],
                 "a=%d b=%d" % (len(a_actions), len(b_actions)))

    match = common.match_actions_to_local(actions, local_a + local_b)
    checks.check("exported clicks match real UIKit touches 1:1 across both apps",
                 len(match["pairs"]) == expected_total
                 and not match["unmatched_actions"] and not match["unmatched_local"],
                 "matched=%d unmatched_actions=%d unmatched_local=%d" % (
                     len(match["pairs"]), len(match["unmatched_actions"]), len(match["unmatched_local"])))
    checks.check("coordinate error vs local UIKit <= %.3f" % common.TOL_XY,
                 bool(match["pairs"]) and match["max_dxy"] <= common.TOL_XY,
                 "max_dxy=%.5f" % match["max_dxy"])
    checks.check("timestamp error vs local UIKit <= %.2fs (unified epoch across processes)" % common.TOL_TS,
                 bool(match["pairs"]) and match["max_dt"] <= common.TOL_TS,
                 "max_dt=%.4fs" % match["max_dt"])

    local_pid_a = sorted({item["pid"] for item in local_a})
    local_pid_b = sorted({item["pid"] for item in local_b})
    action_pid_a = sorted({a.get("process_id") for a in a_actions})
    action_pid_b = sorted({a.get("process_id") for a in b_actions})
    checks.check("process_id of app A events matches app A pid",
                 bool(local_pid_a) and bool(action_pid_a) and set(action_pid_a) <= set(local_pid_a),
                 "local=%s action=%s" % (local_pid_a, action_pid_a))
    checks.check("process_id of app B events matches app B pid",
                 bool(local_pid_b) and bool(action_pid_b) and set(action_pid_b) <= set(local_pid_b),
                 "local=%s action=%s" % (local_pid_b, action_pid_b))
    checks.check("process ids of the two apps are distinct",
                 bool(action_pid_a) and bool(action_pid_b) and not (set(action_pid_a) & set(action_pid_b)),
                 "a=%s b=%s" % (action_pid_a, action_pid_b))

    event_ids = [a.get("event_id") for a in actions]
    touch_ids = [a.get("touch_id") for a in actions]
    checks.check("event_id unique and non-empty across apps",
                 bool(actions) and all(event_ids) and len(set(event_ids)) == len(event_ids), str(event_ids))
    checks.check("touch_id unique and non-empty across apps",
                 bool(actions) and all(touch_ids) and len(set(touch_ids)) == len(touch_ids), str(touch_ids))

    zones = common.expected_zones()
    in_zone = bool(actions) and all(
        common.point_in_rect(a.get("x", -1), a.get("y", -1), zones["tap"]) for a in actions)
    checks.check("all cross-app click coordinates inside TAP zone", in_zone,
                 "zone=%s coords=%s" % (tuple(round(v, 4) for v in zones["tap"]),
                                        [(round(a.get("x", -1), 4), round(a.get("y", -1), 4)) for a in actions]))

    timestamps = [float(a.get("timestamp", 0.0)) for a in actions]
    checks.check("action timestamps ascending (app A events before app B events)",
                 len(timestamps) > 0 and all(timestamps[i] <= timestamps[i + 1] for i in range(len(timestamps) - 1))
                 and bool(a_actions) and bool(b_actions)
                 and max(float(a["timestamp"]) for a in a_actions) < min(float(a["timestamp"]) for a in b_actions),
                 str([round(t, 3) for t in timestamps]))
    now = time.time()
    checks.check("action timestamps inside recording window",
                 bool(timestamps) and all((state["started_epoch"] - 2.0) <= t <= (now + 2.0) for t in timestamps),
                 "start_epoch=%.3f now=%.3f" % (state["started_epoch"], now))

    shot = common.capture_screenshot("cross_app-finish")
    failed = common.record_result(
        TEST_ID, checks,
        logs=[export_path],
        screenshots=[shot["path"]] if shot["ok"] else [],
        notes=[shot["note"]] if shot["note"] else [],
        started_at=started,
        extra={
            "session_id": state["session_id"],
            "local_counts": {"a": len(local_a), "b": len(local_b)},
            "exported_counts": {"a": len(a_actions), "b": len(b_actions)},
            "pids": {"local_a": local_pid_a, "local_b": local_pid_b,
                     "action_a": action_pid_a, "action_b": action_pid_b},
            "max_dt": round(match["max_dt"], 5),
            "max_dxy": round(match["max_dxy"], 5),
            "action_summary": common.summarize_actions(actions),
        },
    )
    common.clear_state(STATE_NAME)
    return 1 if failed else 0


def cmd_abort(args):
    common.http_stop()
    common.clear_state(STATE_NAME)
    print("ABORTED cross_app test state cleared")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_start = sub.add_parser("start")
    p_start.add_argument("--count-a", type=int, default=1)
    p_start.add_argument("--count-b", type=int, default=1)
    sub.add_parser("switch")
    sub.add_parser("finish")
    sub.add_parser("abort")
    args = parser.parse_args()
    if args.command == "start":
        return cmd_start(args)
    if args.command == "switch":
        return cmd_switch(args)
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
