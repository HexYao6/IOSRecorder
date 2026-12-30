#!/usr/bin/env python3
"""Phase 4 regression: very long swipe (>10s, >1024 path points).

Reproduces the 0.4.3 bug where a >= ~9s continuous swipe exceeded the 64KB IPC
message buffer and was silently dropped (turning into a fake multi-second
pause). With 0.4.4 the IPC buffer is 512KB and the path cap 4096 points.

Two-step flow:
  python tests/test_long_swipe.py start
  python tests/test_long_swipe.py finish
  python tests/test_long_swipe.py abort
"""
import argparse
import datetime
import math
import sys
import time

import phase4_common as common

TEST_ID = "long_swipe"
STATE_NAME = "long_swipe"
MIN_DURATION_S = 10.0
OLD_POINT_CAP = 1024
NEW_POINT_CAP = 4096


def point_segment_distance(p, a, b):
    ax, ay, bx, by, px, py = float(a["x"]), float(a["y"]), float(b["x"]), float(b["y"]), float(p["x"]), float(p["y"])
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-18:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def polyline_deviation(points, polyline):
    if not points or not isinstance(polyline, list) or len(polyline) < 2:
        return float("inf")
    return max(min(point_segment_distance(p, polyline[i], polyline[i + 1]) for i in range(len(polyline) - 1))
               for p in points)


def grep_count(pattern):
    rc, out, _ = common.ssh_cmd("grep -c '%s' %s/service.log 2>/dev/null || true" % (pattern, common.DATA_DIR), timeout=30)
    try:
        return int((out.strip().splitlines() or ["0"])[-1] or 0)
    except ValueError:
        return 0


def ipc_stats_since(since_epoch):
    """Counts IPC rejection log lines written at/after since_epoch.

    0.4.6 rotates service.log to service.log.1 at 512KB, so a plain before/after
    delta over the current file goes negative when rotation happens mid-test.
    Reading both files and filtering by the log line timestamp is rotation-proof.
    """
    rc, out, _ = common.ssh_cmd(
        "cat %s/service.log.1 %s/service.log 2>/dev/null | "
        "grep -E 'IPC action (ignored|not accepted)|IPC reply rejected|IPC message too large' || true"
        % (common.DATA_DIR, common.DATA_DIR), timeout=30)
    stats = {"ignored": 0, "not_accepted": 0, "springboard": 0, "non_springboard": 0,
             "reply_rejected": 0, "too_large": 0}
    for line in out.splitlines():
        bar = line.find("|")
        if bar < 0:
            continue
        try:
            ts = datetime.datetime.strptime(line[:bar].strip(), "%Y-%m-%d %H:%M:%S %z").timestamp()
        except ValueError:
            continue
        if ts < since_epoch - 1.0:
            continue
        if "IPC action ignored" in line or "IPC action not accepted" in line:
            if "IPC action ignored" in line:
                stats["ignored"] += 1
            else:
                stats["not_accepted"] += 1
            if "bundle=com.apple.springboard" in line:
                stats["springboard"] += 1
            else:
                stats["non_springboard"] += 1
        elif "IPC reply rejected" in line:
            stats["reply_rejected"] += 1
        elif "IPC message too large" in line:
            stats["too_large"] += 1
    return stats


def springboard_reject_count():
    """Rejections of SpringBoard's duplicate copy of a foreground app gesture
    are expected dedupe behaviour (the app copy is kept), not a lost action."""
    rc, out, _ = common.ssh_cmd(
        "grep 'IPC action not accepted' %s/service.log 2>/dev/null | grep -c 'bundle=com.apple.springboard' || true" % common.DATA_DIR,
        timeout=30)
    try:
        return int((out.strip().splitlines() or ["0"])[-1] or 0)
    except ValueError:
        return 0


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
    resp, payload = common.http_start(idle_timeout_s=0, max_duration_s=0, pause_threshold=0)
    if resp.status_code != 200 or not isinstance(payload, dict):
        print("FAIL - POST /record/start -> %s %s" % (resp.status_code, payload))
        return 1

    common.save_state(STATE_NAME, {
        "session_id": payload["session_id"],
        "baseline": baseline,
        "started_at": started,
        "started_epoch": time.time(),
        "app": common.TESTAPP_A,
        "ipc_reject_baseline": grep_count("IPC action not accepted"),
        "ipc_sb_reject_baseline": springboard_reject_count(),
        "ipc_reply_baseline": grep_count("IPC reply rejected"),
        "ipc_toolarge_baseline": grep_count("IPC message too large"),
    })
    print("READY session=%s app=%s baseline=%d" % (payload["session_id"], common.TESTAPP_A, baseline))
    print("请在 RecTest A 的【滑动区域 SWIPE】内按住并**连续滑动 12 秒以上**再抬起：")
    print("  - 手指不要离开屏幕，可在绿色区域内来回画圈 / 画波浪线；")
    print("  - 中途也不要一直静止（静止会被判为长按），保持移动即可；")
    print("  - 保持 12 秒以上后抬起手指，然后运行: python tests/test_long_swipe.py finish")
    return 0


def cmd_finish(args):
    state = common.load_state(STATE_NAME)
    if state is None:
        print("FAIL - no long_swipe state found; run 'python tests/test_long_swipe.py start' first")
        return 1
    started = state["started_at"]
    checks = common.Checks()
    try:
        common.read_local_log()
    except RuntimeError as exc:
        print("FAIL - device local touch log unreachable; run scripts/start_proxy.ps1 then retry finish")
        print("       %s" % exc)
        return 1
    time.sleep(0.3)

    resp, stop_payload = common.http_stop()
    stop_code = ""
    if isinstance(stop_payload, dict) and isinstance(stop_payload.get("error"), dict):
        stop_code = str(stop_payload["error"].get("code") or "")
    stop_ok = ((resp.status_code == 200 and isinstance(stop_payload, dict)
                and stop_payload.get("status") == "stopped")
               # Idempotent replay/auto-stop: the session is already stopped and
               # the export below still has to match the recorded session id.
               or (resp.status_code == 409 and stop_code == "not_recording"))
    checks.check("POST /record/stop -> 200 stopped (or session already stopped)",
                 stop_ok, "status=%s body=%s" % (resp.status_code, stop_payload))

    resp, doc = common.http_export()
    export_ok = resp.status_code == 200 and isinstance(doc, dict)
    checks.check("GET /record/export -> 200 JSON document", export_ok, "status=%s" % resp.status_code)
    if not export_ok:
        common.record_result(TEST_ID, checks, started_at=started)
        common.clear_state(STATE_NAME)
        return 1

    export_path = common.save_json_log("long-swipe-export.json", doc)
    entries = common.read_local_log()
    new_entries = entries[state["baseline"]:]
    local = common.local_gestures(new_entries, bundle=state["app"], zone="swipe", type_="swipe")
    actions = doc.get("actions") if isinstance(doc.get("actions"), list) else []
    swipes = [a for a in actions if isinstance(a, dict) and a.get("type") == "swipe"]

    checks.check("export session_id matches recording start",
                 doc.get("session_id") == state["session_id"],
                 "export=%s expected=%s" % (doc.get("session_id"), state["session_id"]))
    schema_errors = common.validate_json.validate_document(doc)
    checks.check("export passes recording.schema.json", not schema_errors, str(schema_errors[:3]))

    pauses = [a for a in actions if a.get("type") == "pause"]
    checks.check("no synthetic pause actions (pause_threshold was 0)", not pauses,
                 "pauses=%d" % len(pauses))

    long_local = max(local, key=lambda e: e["dur"]) if local else None
    long_swipe = max(swipes, key=lambda a: float(a.get("duration", 0))) if swipes else None
    checks.check("local UIKit log recorded a long swipe >= %.0fs in SWIPE zone" % MIN_DURATION_S,
                 long_local is not None and long_local["dur"] >= MIN_DURATION_S,
                 "local=%d max_dur=%s" % (len(local), round(long_local["dur"], 4) if long_local else None))
    checks.check("export contains the long swipe (duration >= %.0fs, test app A)" % MIN_DURATION_S,
                 long_swipe is not None and float(long_swipe.get("duration", 0)) >= MIN_DURATION_S
                 and long_swipe.get("bundle_id") == state["app"],
                 "swipes=%d max_dur=%s bundle=%s" % (
                     len(swipes), round(float(long_swipe.get("duration", 0)), 4) if long_swipe else None,
                     long_swipe.get("bundle_id") if long_swipe else None))

    if long_swipe is None or long_local is None:
        common.record_result(TEST_ID, checks, logs=[export_path], started_at=started)
        common.clear_state(STATE_NAME)
        return 1

    path = long_swipe.get("path") if isinstance(long_swipe.get("path"), list) else []
    times = long_swipe.get("path_t") if isinstance(long_swipe.get("path_t"), list) else []
    duration = float(long_swipe.get("duration", 0))
    pts = len(path)
    checks.check("long swipe kept more than the old 1024-point cap and stays within 4096",
                 OLD_POINT_CAP < pts <= NEW_POINT_CAP, "points=%d" % pts)
    times_ok = (len(times) == pts and pts >= 2 and abs(float(times[0])) <= 1e-6
                and abs(float(times[-1]) - duration) <= 1e-3
                and all(float(times[i]) >= float(times[i - 1]) - 1e-9 for i in range(1, len(times))))
    checks.check("path_t aligned with path (same length, 0..duration, monotonic)", times_ok,
                 "path=%d path_t=%d first_last=%s" % (
                     pts, len(times), (times[0], times[-1]) if times else None))

    gaps = [(float(times[i]) - float(times[i - 1])) * 1000.0 for i in range(1, len(times))]
    med = sorted(gaps)[len(gaps) // 2] if gaps else None
    max_gap = max(gaps) if gaps else None
    checks.check("sampling density maintained through the long swipe (median gap <= 12ms)",
                 med is not None and med <= 12.0, "median_gap_ms=%s n=%d" % (round(med, 2) if med else None, len(gaps)))
    # A finger held still mid-gesture produces no UIKit move events, so the
    # path legitimately has a long time gap whose endpoints are the same spot.
    # Truncation instead shows up as a long gap while the finger has moved.
    moving_gaps = []
    stationary_gaps = []
    for i in range(1, pts):
        gap_ms = (float(times[i]) - float(times[i - 1])) * 1000.0
        if gap_ms <= 2000.0:
            continue
        dx = abs(float(path[i]["x"]) - float(path[i - 1]["x"]))
        dy = abs(float(path[i]["y"]) - float(path[i - 1]["y"]))
        if max(dx, dy) <= 0.01:
            stationary_gaps.append(gap_ms)
        else:
            moving_gaps.append(gap_ms)
    max_moving_gap = max(moving_gaps) if moving_gaps else 0.0
    max_stationary_gap = max(stationary_gaps) if stationary_gaps else 0.0
    checks.check("trajectory covers the whole gesture without truncation (moving gaps <= 2000ms; stationary holds allowed)",
                 not moving_gaps,
                 "max_moving_gap_ms=%s longest_stationary_hold_ms=%s duration=%.1fs" % (
                     round(max_moving_gap, 1), round(max_stationary_gap, 1), duration))
    checks.check("path starts at start and ends at end",
                 pts >= 2 and abs(path[0]["x"] - long_swipe["start"]["x"]) <= 0.002
                 and abs(path[0]["y"] - long_swipe["start"]["y"]) <= 0.002
                 and abs(path[-1]["x"] - long_swipe["end"]["x"]) <= 0.002
                 and abs(path[-1]["y"] - long_swipe["end"]["y"]) <= 0.002,
                 "first=%s last=%s" % (path[0] if path else None, path[-1] if path else None))

    # 1:1 against the real touch from the test app
    dt = abs(float(long_swipe["timestamp"]) - long_local["ts"])
    ddur = abs(duration - long_local["dur"])
    dxy = max(abs(long_swipe["start"]["x"] - long_local["start"]["x"]),
              abs(long_swipe["start"]["y"] - long_local["start"]["y"]),
              abs(long_swipe["end"]["x"] - long_local["end"]["x"]),
              abs(long_swipe["end"]["y"] - long_local["end"]["y"]))
    checks.check("long swipe matches real UIKit touch (timestamp <= 0.25s, duration <= 0.10s, coords <= 0.015)",
                 dt <= common.TOL_TS and ddur <= common.TOL_DUR and dxy <= common.TOL_XY,
                 "dt=%.4f ddur=%.4f dxy=%.5f" % (dt, ddur, dxy))
    local_path = long_local.get("path") if isinstance(long_local.get("path"), list) else []
    dev_e = polyline_deviation(path, local_path)
    dev_l = polyline_deviation(local_path, path)
    checks.check("trajectory stays on real finger path (export->local polyline <= 0.03)",
                 dev_e <= 0.03, "max_dev=%.5f local_pts=%d" % (dev_e, len(local_path)))
    checks.check("real finger samples are explained by exported trajectory (local->export <= 0.03)",
                 dev_l <= 0.03, "max_dev=%.5f" % dev_l)

    stats = ipc_stats_since(float(state.get("started_epoch") or 0.0))
    rejected_total = stats["ignored"] + stats["not_accepted"]
    non_sb_rejects = stats["non_springboard"]
    checks.check("no IPC rejections for test-app actions (SpringBoard duplicate drops ignored)",
                 non_sb_rejects == 0 and stats["too_large"] == 0
                 and stats["reply_rejected"] == rejected_total
                 and stats["springboard"] in (0, 1),
                 "non_springboard_rejects=+%d springboard_duplicates=+%d reply_rejected=+%d too_large=+%d" % (
                     non_sb_rejects, stats["springboard"], stats["reply_rejected"], stats["too_large"]))

    shot = common.capture_screenshot("long-swipe-finish")
    omitted = [a.get("event_id") for a in actions if a.get("event_id") not in (None, "")]
    failed = common.record_result(
        TEST_ID, checks,
        logs=[export_path],
        screenshots=[shot["path"]] if shot["ok"] else [],
        notes=[shot["note"]] if shot["note"] else [],
        started_at=started,
        extra={
            "session_id": state["session_id"],
            "long_swipe_duration": round(duration, 4),
            "long_swipe_points": pts,
            "local_points": len(local_path),
            "median_gap_ms": round(med, 2) if med else None,
            "max_gap_ms": round(max_gap, 2) if max_gap else None,
            "ipc_rejections_since_start": stats,
            "max_moving_gap_ms": round(max_moving_gap, 2),
            "longest_stationary_hold_ms": round(max_stationary_gap, 2),
            "dev_export_to_local": round(dev_e, 5),
            "dev_local_to_export": round(dev_l, 5),
            "action_summary": common.summarize_actions(actions),
        },
    )
    common.clear_state(STATE_NAME)
    return 1 if failed else 0


def cmd_abort(args):
    common.http_stop()
    common.clear_state(STATE_NAME)
    print("ABORTED long_swipe test state cleared")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("start")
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
