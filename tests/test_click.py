#!/usr/bin/env python3
"""Phase 4: real UIKit click test on RecorderTestA.

Two-step flow (touch actions must be performed by a human on the device):
  python tests/test_click.py start [--count 3]
  python tests/test_click.py finish
  python tests/test_click.py abort
"""
import argparse
import sys
import time

import phase4_common as common

TEST_ID = "click"
STATE_NAME = "click"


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
        "count": args.count,
        "started_at": started,
        "started_epoch": time.time(),
        "app": common.TESTAPP_A,
    })
    print("READY session=%s app=%s baseline=%d count=%d" % (payload["session_id"], common.TESTAPP_A, baseline, args.count))
    print("请在 RecorderTestA 的【点击区域 TAP】内点击 %d 次（每次轻点即抬起，不要移动手指），完成后运行:" % args.count)
    print("  python tests/test_click.py finish")
    return 0


def cmd_finish(args):
    state = common.load_state(STATE_NAME)
    if state is None:
        print("FAIL - no click state found; run 'python tests/test_click.py start' first")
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

    export_path = common.save_json_log("click-export.json", doc)
    entries = common.read_local_log()
    new_entries = entries[state["baseline"]:]
    local = common.local_gestures(new_entries, bundle=state["app"], zone="tap", type_="click")
    actions = doc.get("actions") if isinstance(doc.get("actions"), list) else []

    checks.check("export session_id matches recording start",
                 doc.get("session_id") == state["session_id"],
                 "export=%s expected=%s" % (doc.get("session_id"), state["session_id"]))
    schema_errors = common.validate_json.validate_document(doc)
    checks.check("export passes recording.schema.json", not schema_errors, str(schema_errors[:3]))

    checks.check("local UIKit log recorded exactly %d tap clicks" % state["count"],
                 len(local) == state["count"],
                 "local_tap_clicks=%d new_local_entries=%d" % (len(local), len(new_entries)))
    checks.check("export contains exactly %d clicks from test app A (no duplicates)" % state["count"],
                 len(actions) == state["count"]
                 and all(a.get("type") == "click" and a.get("bundle_id") == state["app"] for a in actions),
                 "actions=%s" % common.summarize_actions(actions))

    match = common.match_actions_to_local(actions, local)
    checks.check("exported clicks match real UIKit touches 1:1",
                 len(match["pairs"]) == state["count"] and not match["unmatched_actions"] and not match["unmatched_local"],
                 "matched=%d unmatched_actions=%d unmatched_local=%d" % (
                     len(match["pairs"]), len(match["unmatched_actions"]), len(match["unmatched_local"])))
    checks.check("coordinate error vs local UIKit <= %.3f" % common.TOL_XY,
                 bool(match["pairs"]) and match["max_dxy"] <= common.TOL_XY,
                 "max_dxy=%.5f" % match["max_dxy"])
    checks.check("timestamp error vs local UIKit <= %.2fs" % common.TOL_TS,
                 bool(match["pairs"]) and match["max_dt"] <= common.TOL_TS,
                 "max_dt=%.4fs" % match["max_dt"])

    zones = common.expected_zones()
    in_zone = bool(actions) and all(common.point_in_rect(a.get("x", -1), a.get("y", -1), zones["tap"]) for a in actions)
    checks.check("all click coordinates inside TAP zone",
                 in_zone,
                 "zone=%s coords=%s" % (tuple(round(v, 4) for v in zones["tap"]),
                                        [(round(a.get("x", -1), 4), round(a.get("y", -1), 4)) for a in actions]))

    timestamps = [float(a.get("timestamp", 0.0)) for a in actions]
    checks.check("action timestamps ascending",
                 len(timestamps) > 0 and all(timestamps[i] <= timestamps[i + 1] for i in range(len(timestamps) - 1)),
                 str([round(t, 3) for t in timestamps]))
    now = time.time()
    checks.check("action timestamps inside recording window",
                 bool(timestamps) and all((state["started_epoch"] - 2.0) <= t <= (now + 2.0) for t in timestamps),
                 "start_epoch=%.3f now=%.3f ts=%s" % (state["started_epoch"], now, [round(t, 3) for t in timestamps]))

    event_ids = [a.get("event_id") for a in actions]
    touch_ids = [a.get("touch_id") for a in actions]
    checks.check("event_id unique and non-empty",
                 bool(actions) and all(event_ids) and len(set(event_ids)) == len(event_ids),
                 str(event_ids))
    checks.check("touch_id unique and non-empty",
                 bool(actions) and all(touch_ids) and len(set(touch_ids)) == len(touch_ids),
                 str(touch_ids))

    local_pids = sorted({item["pid"] for item in local})
    action_pids = sorted({a.get("process_id") for a in actions})
    checks.check("process_id matches test app A pid from local log",
                 bool(local_pids) and all(pid in local_pids for pid in action_pids),
                 "local_pids=%s action_pids=%s" % (local_pids, action_pids))

    shot = common.capture_screenshot("click-finish")
    failed = common.record_result(
        TEST_ID, checks,
        logs=[export_path],
        screenshots=[shot["path"]] if shot["ok"] else [],
        notes=[shot["note"]] if shot["note"] else [],
        started_at=started,
        extra={
            "session_id": state["session_id"],
            "expected_count": state["count"],
            "local_tap_clicks": len(local),
            "exported_actions": len(actions),
            "max_dt": round(match["max_dt"], 5),
            "max_dxy": round(match["max_dxy"], 5),
            "action_summary": common.summarize_actions(actions),
            "zone_tap": [round(v, 4) for v in zones["tap"]],
        },
    )
    common.clear_state(STATE_NAME)
    return 1 if failed else 0


def cmd_abort(args):
    common.http_stop()
    common.clear_state(STATE_NAME)
    print("ABORTED click test state cleared")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_start = sub.add_parser("start")
    p_start.add_argument("--count", type=int, default=3)
    p_finish = sub.add_parser("finish")
    p_abort = sub.add_parser("abort")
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
