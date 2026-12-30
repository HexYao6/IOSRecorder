#!/usr/bin/env python3
"""Console integration test: recorded pauses + resolution-annotated export.

Runs through the local web console backend (app/server.py, default 127.0.0.1:8765)
so the full path console -> device -> export -> schema is exercised.

Two-step flow (touch actions must be performed by a human on the device):
  python tests/test_console_pause.py start [--threshold 1.0]
  python tests/test_console_pause.py finish
  python tests/test_console_pause.py abort
  python tests/test_console_pause.py verify --export logs/tests/console-pause-export.json

The assertions are written against invariants (gap >= threshold <-> pause exists,
pause fields, pixel conversion), so any number of taps / pauses is accepted.
"""
import argparse
import json
import os
import sys
import time

import requests

import phase4_common as common

TEST_ID = "console_pause"
STATE_NAME = "console_pause"
# The console default port is 8766 (app/server.py DEFAULT_UI_PORT); override with
# IOSRECORDER_UI when the console runs elsewhere (e.g. http://127.0.0.1:8770).
UI = os.environ.get("IOSRECORDER_UI", "http://127.0.0.1:8766").rstrip("/")
TAP_ZONE = "tap"


def _ui():
    session = requests.Session()
    session.trust_env = False
    return session


def verify_document(doc, local_entries, threshold, checks, capture_pixels=(1125, 2436)):
    """Validate pause synthesis, pixel fields and metadata for one export doc."""
    schema_errors = common.validate_json.validate_document(doc)
    checks.check("export passes recording.schema.json", not schema_errors, str(schema_errors[:3]))
    actions = doc.get("actions") if isinstance(doc.get("actions"), list) else []
    types = [a.get("type") for a in actions]
    clicks = [a for a in actions if a.get("type") == "click"]
    pauses = [a for a in actions if a.get("type") == "pause"]

    checks.check("export only contains click / pause actions in this test",
                 bool(actions) and all(t in ("click", "pause") for t in types), str(types))
    checks.check("first and last actions are real clicks (no leading/trailing pause)",
                 bool(types) and types[0] == "click" and types[-1] == "click",
                 str(types[:3]) + "..." + str(types[-3:]))

    # Walk the sequence: each click is followed by either another click
    # (gap < threshold, no pause) or a pause + click (gap >= threshold).
    defects = []
    pause_info = []
    quick_pairs = 0
    index = 0
    while index < len(actions):
        current = actions[index]
        if current.get("type") != "click":
            defects.append("unexpected %s at %d" % (current.get("type"), index))
            index += 1
            continue
        nxt = actions[index + 1] if index + 1 < len(actions) else None
        if nxt is not None and nxt.get("type") == "pause":
            after = actions[index + 2] if index + 2 < len(actions) else None
            if after is None or after.get("type") != "click":
                defects.append("pause at %d not followed by click" % (index + 1))
                index += 2
                continue
            prev_end = float(current["timestamp"]) + float(current.get("duration", 0) or 0)
            gap = float(after["timestamp"]) - prev_end
            dur = float(nxt.get("duration", 0))
            expected_id = "pause-" + str(current.get("event_id"))
            ok = (abs(dur - gap) <= 1e-3 and dur >= threshold - 1e-9
                  and abs(float(nxt.get("timestamp", 0)) - prev_end) <= 1e-3
                  and nxt.get("bundle_id") == current.get("bundle_id")
                  and nxt.get("event_id") == expected_id
                  and nxt.get("after_event_id") == current.get("event_id"))
            if not ok:
                defects.append("pause@%d dur=%.4f gap=%.4f ts=%s prev_end=%.4f" % (
                    index + 1, dur, gap, nxt.get("timestamp"), prev_end))
            pause_info.append({"after": current.get("event_id"), "duration": round(dur, 4),
                               "gap": round(gap, 4), "event_id": nxt.get("event_id")})
            # continue from the click that follows the pause, it may start its own gap
            index += 2
            continue
        if nxt is not None:
            if nxt.get("type") != "click":
                defects.append("unexpected %s after click at %d" % (nxt.get("type"), index))
            else:
                gap = float(nxt["timestamp"]) - float(current["timestamp"])
                if gap >= threshold - 1e-9:
                    defects.append("missing pause between clicks with gap=%.4f >= threshold %.4f" % (gap, threshold))
                elif gap > 0:
                    quick_pairs += 1
        index += 1

    checks.check("every gap >= threshold has a pause; pauses: duration == gap, timestamp == prev end, "
                 "event_id=pause-<prev>, after_event_id/bundle linked",
                 not defects and len(pauses) == len(pause_info), "; ".join(defects[:4]) or str(pause_info))
    max_pause = max([p["duration"] for p in pause_info], default=0.0)
    if threshold >= 0.2:
        checks.check("at least one long pause captured (>= 3s)", max_pause >= 3.0,
                     "max_pause=%.3fs pauses=%d" % (max_pause, len(pause_info)))
        checks.check("at least one click pair below threshold produced no pause", quick_pairs >= 1,
                     "quick_pairs=%d threshold=%.2f" % (quick_pairs, threshold))
    else:
        # With a sub-200ms threshold a human "quick pair" cannot be produced on
        # purpose; the invariant walk above already proves every gap >= threshold
        # received a pause and that any adjacent clicks stayed below the threshold.
        checks.check("sub-second threshold (%.0f ms) produced a pause for every gap"
                     % (threshold * 1000.0), len(pause_info) >= 1, "pauses=%d quick_pairs=%d" % (len(pause_info), quick_pairs))

    local_clicks = common.local_gestures(local_entries, bundle=common.TESTAPP_A, zone=TAP_ZONE, type_="click")
    checks.check("every real UIKit tap is exported exactly once (no duplicates, none lost)",
                 len(local_clicks) == len(clicks) and all(c.get("bundle_id") == common.TESTAPP_A for c in clicks),
                 "local_taps=%d exported_clicks=%d" % (len(local_clicks), len(clicks)))
    exported_ts = [round(float(c["timestamp"]), 3) for c in clicks]
    local_ts = [round(float(e["ts"]), 3) for e in local_clicks]
    ts_ok = len(local_ts) == len(exported_ts) and all(
        abs(a - b) <= common.TOL_TS for a, b in zip(sorted(local_ts), sorted(exported_ts)))
    checks.check("click timestamps match the local UIKit touch log (<= %.2fs)" % common.TOL_TS, ts_ok,
                 "local=%s exported=%s" % (local_ts[:6], exported_ts[:6]))
    ids = [a.get("event_id") for a in actions]
    checks.check("event_id unique and non-empty across clicks and pauses",
                 all(ids) and len(set(ids)) == len(ids), str(len(ids)))

    # screen metadata + pixel fields for the auto (connected device) target
    pw, ph = capture_pixels
    screen = doc.get("screen")
    checks.check("export carries capture screen metadata (%dx%d @3x / 375x812 pt)" % (pw, ph),
                 isinstance(screen, dict) and screen.get("pixels_width") == pw and screen.get("pixels_height") == ph
                 and screen.get("points_width") == 375 and screen.get("points_height") == 812 and screen.get("scale") == 3,
                 str(screen))
    target = doc.get("target_screen") or {}
    checks.check("target_screen auto resolved to the connected device",
                 target.get("source") == "device" and target.get("pixels_width") == pw
                 and target.get("pixels_height") == ph and target.get("label") == "当前连接手机",
                 str(target))
    px_ok = bool(clicks)
    px_detail = []
    for a in clicks:
        exp_x = round(float(a["x"]) * pw, 1)
        exp_y = round(float(a["y"]) * ph, 1)
        px_detail.append((a.get("x_px"), exp_x, a.get("y_px"), exp_y))
        if abs(float(a.get("x_px", -1)) - exp_x) > 0.11 or abs(float(a.get("y_px", -1)) - exp_y) > 0.11:
            px_ok = False
    checks.check("click actions carry x_px / y_px converted for %dx%d" % (pw, ph), px_ok, str(px_detail[:3]))
    checks.check("pause actions carry no pixel coordinates",
                 all("x_px" not in p and "y_px" not in p for p in pauses), str(len(pauses)))
    return {"types": types, "pauses": pause_info, "max_pause": round(max_pause, 4),
            "quick_pairs": quick_pairs, "clicks": len(clicks), "local_clicks": len(local_clicks)}


def cmd_start(args):
    started = common.now_iso()
    if not common.tcp_open(2222) or not common.tcp_open(18080):
        checks = common.Checks()
        checks.check("iproxy ports 2222/18080 reachable", False, "start the console (connect) and scripts/start_proxy.ps1")
        common.record_result(TEST_ID, checks, started_at=started)
        return 1
    ui = _ui()
    try:
        status = ui.get(UI + "/api/status", timeout=10).json()
    except Exception as exc:  # noqa: BLE001
        print("FAIL - console not reachable on %s: %s" % (UI, exc))
        return 1
    if not status.get("connected"):
        print("FAIL - console is not connected to the device: %s" % status.get("error"))
        return 1
    health = status.get("health") or {}
    if str(health.get("version", "")).split(".") < ["0", "4", "2"]:
        print("WARN - device plugin version is %s (pause_threshold needs 0.4.2+)" % health.get("version"))

    ui.post(UI + "/api/record/stop", json={}, timeout=8)
    common.kill_test_apps()
    rc, out, err = common.launch_app(common.TESTAPP_A, wait=2.4)
    if rc != 0:
        print("FAIL - could not launch test app A: %s %s" % (out, err))
        return 1

    baseline = len(common.read_local_log())
    resp = ui.post(UI + "/api/record/start",
                   json={"events": ["click", "swipe", "long_press"], "pause_threshold": args.threshold}, timeout=10)
    payload = resp.json()
    if resp.status_code != 200 or not payload.get("ok"):
        print("FAIL - console start -> %s %s" % (resp.status_code, payload))
        return 1
    common.save_state(STATE_NAME, {
        "session_id": payload["session_id"],
        "threshold": args.threshold,
        "baseline": baseline,
        "started_at": started,
        "started_epoch": time.time(),
        "app": common.TESTAPP_A,
    })
    print("READY session=%s threshold=%s app=%s baseline=%d" % (
        payload["session_id"], args.threshold, common.TESTAPP_A, baseline))
    if args.threshold <= 0.2:
        print("请在 RecTest A 的【点击区域 TAP】内轻点 3 次，每次间隔约 0.5–2 秒（%.0fms 阈值下每次间隔都会产生 pause）" % (args.threshold * 1000))
    else:
        print("请在 RecTest A 的【点击区域 TAP】内：")
        print("  1) 轻点 1 次（点击 1）")
        print("  2) 静止等待约 5 秒（不要碰屏幕）")
        print("  3) 轻点 1 次（点击 2）")
        print("  4) 然后 1 秒内再轻点 1 次（点击 3，间隔小于阈值，不应产生停顿）")
    print("完成后运行: python tests/test_console_pause.py finish")
    return 0


def cmd_finish(args):
    state = common.load_state(STATE_NAME)
    if state is None:
        print("FAIL - no pause state found; run 'python tests/test_console_pause.py start' first")
        return 1
    started = state["started_at"]
    threshold = float(state["threshold"])
    checks = common.Checks()
    ui = _ui()
    time.sleep(0.3)

    live = ui.get(UI + "/api/record/live?limit=2000", timeout=15).json()
    checks.check("live snapshot while recording returns ok", bool(live.get("ok")), str(live)[:160])

    resp = ui.post(UI + "/api/record/stop", json={}, timeout=10)
    stop_payload = resp.json()
    checks.check("console stop -> ok", resp.status_code == 200 and stop_payload.get("ok"), str(stop_payload)[:160])

    resp = ui.post(UI + "/api/export", json={"target": "auto"}, timeout=20)
    export_payload = resp.json()
    export_ok = resp.status_code == 200 and export_payload.get("ok")
    checks.check("console export (target=auto) -> ok", export_ok, str(export_payload)[:200])
    if not export_ok:
        common.record_result(TEST_ID, checks, started_at=started)
        common.clear_state(STATE_NAME)
        return 1
    export = export_payload["export"]
    doc = ui.get(UI + "/api/exports/" + export["file"], timeout=15).json()
    export_path = common.save_json_log("console-pause-export.json", doc)
    checks.check("export session_id matches recording start", doc.get("session_id") == state["session_id"],
                 "export=%s expected=%s" % (doc.get("session_id"), state["session_id"]))

    entries = common.read_local_log()[state["baseline"]:]
    info = verify_document(doc, entries, threshold, checks)

    # second export with the iPhone XR preset: pixel values must follow 828x1792
    resp2 = ui.post(UI + "/api/export", json={"target": "iphone-xr"}, timeout=20)
    p2 = resp2.json()
    ok2 = resp2.status_code == 200 and p2.get("ok")
    checks.check("console export (target=iphone-xr) -> ok", ok2, str(p2)[:160])
    xr_info = {}
    if ok2:
        doc2 = ui.get(UI + "/api/exports/" + p2["export"]["file"], timeout=15).json()
        t2 = doc2.get("target_screen") or {}
        c2 = [a for a in doc2.get("actions", []) if a.get("type") == "click"]
        base = [a for a in doc.get("actions", []) if a.get("type") == "click"]
        px2_ok = bool(c2) and all(
            abs(float(a["x_px"]) - round(float(a["x"]) * 828, 1)) <= 0.11
            and abs(float(a["y_px"]) - round(float(a["y"]) * 1792, 1)) <= 0.11 for a in c2)
        checks.check("iPhone XR preset: target_screen 828x1792 and x_px/y_px scaled accordingly",
                     t2.get("id") == "iphone-xr" and t2.get("pixels_width") == 828 and t2.get("pixels_height") == 1792
                     and p2["export"]["schema_valid"] and px2_ok,
                     "%s %s" % (t2, [(a.get("x_px"), a.get("y_px")) for a in c2[:2]]))
        checks.check("XR export keeps normalized coordinates unchanged",
                     len(c2) == len(base) and all(
                         abs(float(a["x"]) - float(b["x"])) < 1e-9 and abs(float(a["y"]) - float(b["y"])) < 1e-9
                         for a, b in zip(c2, base)),
                     "clicks=%d" % len(c2))
        xr_info = {"target": t2, "clicks_x_px": [a.get("x_px") for a in c2[:3]],
                   "clicks_y_px": [a.get("y_px") for a in c2[:3]]}

    failed = common.record_result(
        TEST_ID, checks,
        logs=[export_path],
        started_at=started,
        extra={
            "session_id": state["session_id"],
            "pause_threshold": threshold,
            "action_types": info["types"],
            "pauses": info["pauses"],
            "max_pause_duration": info["max_pause"],
            "quick_pairs_without_pause": info["quick_pairs"],
            "screen": doc.get("screen"),
            "target_screen": doc.get("target_screen"),
            "xr_export": xr_info,
        },
    )
    common.clear_state(STATE_NAME)
    return 1 if failed else 0


def cmd_verify(args):
    """Re-evaluate an existing export document offline (no device interaction)."""
    doc = json.loads(open(args.export, encoding="utf-8").read())
    first = min(float(a["timestamp"]) for a in doc["actions"])
    last = max(float(a["timestamp"]) + float(a.get("duration", 0) or 0) for a in doc["actions"])
    entries = [e for e in common.read_local_log()
               if first - 5.0 <= float(e.get("ts", 0)) <= last + 5.0 and e.get("bundle") == common.TESTAPP_A]
    checks = common.Checks()
    info = verify_document(doc, entries, args.threshold, checks)
    failed = common.record_result(
        TEST_ID, checks,
        logs=[common.save_json_log("console-pause-export.json", doc)],
        extra={"session_id": doc.get("session_id"), "pause_threshold": args.threshold,
               "action_types": info["types"], "pauses": info["pauses"],
               "max_pause_duration": info["max_pause"], "quick_pairs_without_pause": info["quick_pairs"],
               "screen": doc.get("screen"), "target_screen": doc.get("target_screen"),
               "verified_from": args.export},
    )
    return 1 if failed else 0


def cmd_abort(args):
    ui = _ui()
    try:
        ui.post(UI + "/api/record/stop", json={}, timeout=8)
    except Exception:  # noqa: BLE001
        pass
    common.clear_state(STATE_NAME)
    print("ABORTED console pause test state cleared")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_start = sub.add_parser("start")
    p_start.add_argument("--threshold", type=float, default=0.05)
    sub.add_parser("finish")
    sub.add_parser("abort")
    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--export", default="logs/tests/console-pause-export.json")
    p_verify.add_argument("--threshold", type=float, default=0.05)
    args = parser.parse_args()
    if args.command == "start":
        return cmd_start(args)
    if args.command == "finish":
        return cmd_finish(args)
    if args.command == "abort":
        return cmd_abort(args)
    if args.command == "verify":
        return cmd_verify(args)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        common.record_error(TEST_ID, "%s: %s" % (type(exc).__name__, exc))
        print("FAIL - unexpected error: %s: %s" % (type(exc).__name__, exc))
        sys.exit(1)
