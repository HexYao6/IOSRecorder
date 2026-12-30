#!/usr/bin/env python3
"""Phase 4: real UIKit swipe test on RecorderTestA.

Two-step flow:
  python tests/test_swipe.py start [--directions right,left,up]
  python tests/test_swipe.py finish
  python tests/test_swipe.py abort
"""
import argparse
import math
import sys
import time

import phase4_common as common

TEST_ID = "swipe"
STATE_NAME = "swipe"
DIRECTION_LABEL = {"right": "向右 →", "left": "向左 ←", "up": "向上 ↑", "down": "向下 ↓"}


def parse_directions(text):
    items = [part.strip().lower() for part in text.split(",") if part.strip()]
    for item in items:
        if item not in DIRECTION_LABEL:
            raise ValueError("unsupported direction: %s" % item)
    if not items:
        raise ValueError("no directions given")
    return items


def local_direction(entry):
    return common.swipe_direction({"start": entry["start"], "end": entry["end"]})


def point_distance(a, b):
    return math.hypot(float(a["x"]) - float(b["x"]), float(a["y"]) - float(b["y"]))


def directed_hausdorff(points, others):
    if not points:
        return 0.0
    if not others:
        return float("inf")
    return max(min(point_distance(p, q) for q in others) for p in points)


def path_hausdorff(path_a, path_b):
    return max(directed_hausdorff(path_a, path_b), directed_hausdorff(path_b, path_a))


def point_segment_distance(p, a, b):
    ax, ay, bx, by, px, py = float(a["x"]), float(a["y"]), float(b["x"]), float(b["y"]), float(p["x"]), float(p["y"])
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-18:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def directed_polyline_deviation(points, polyline):
    """Max distance from each point to the polyline (point-to-segment, not
    point-to-vertex: the local test-app log decimates its samples, so exported
    intermediate points legitimately fall between local vertices)."""
    if not points or not isinstance(polyline, list) or len(polyline) < 2:
        return float("inf")
    return max(min(point_segment_distance(p, polyline[i], polyline[i + 1]) for i in range(len(polyline) - 1))
               for p in points)


def endpoints_match(path, start, end, tolerance=0.002):
    if not isinstance(path, list) or len(path) < 2:
        return False
    first, last = path[0], path[-1]
    return (abs(first["x"] - start["x"]) <= tolerance and abs(first["y"] - start["y"]) <= tolerance
            and abs(last["x"] - end["x"]) <= tolerance and abs(last["y"] - end["y"]) <= tolerance)


def cmd_start(args):
    started = common.now_iso()
    try:
        directions = parse_directions(args.directions)
    except ValueError as exc:
        print("FAIL - %s" % exc)
        return 1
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
        "directions": directions,
        "started_at": started,
        "started_epoch": time.time(),
        "app": common.TESTAPP_A,
    })
    print("READY session=%s app=%s baseline=%d directions=%s" % (
        payload["session_id"], common.TESTAPP_A, baseline, ",".join(directions)))
    print("请在 RecorderTestA 的【滑动区域 SWIPE】内依次滑动 %d 次：%s（每次滑动距离不少于屏幕宽度的 1/5），完成后运行:" % (
        len(directions), "、".join(DIRECTION_LABEL[d] for d in directions)))
    print("  python tests/test_swipe.py finish")
    return 0


def cmd_finish(args):
    state = common.load_state(STATE_NAME)
    if state is None:
        print("FAIL - no swipe state found; run 'python tests/test_swipe.py start' first")
        return 1

    started = state["started_at"]
    expected_dirs = state["directions"]
    count = len(expected_dirs)
    checks = common.Checks()
    # Pre-flight: ground truth lives on the device. If the SSH tunnel died while
    # the user was swiping, keep the recording and state intact so `finish` can
    # be retried once the tunnel is back instead of failing the product test.
    try:
        common.read_local_log()
    except RuntimeError as exc:
        print("FAIL - device local touch log unreachable; run scripts/start_proxy.ps1 then retry finish")
        print("       %s" % exc)
        print("       recording session kept: %s" % state["session_id"])
        return 1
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

    export_path = common.save_json_log("swipe-export.json", doc)
    entries = common.read_local_log()
    new_entries = entries[state["baseline"]:]
    local = common.local_gestures(new_entries, bundle=state["app"], zone="swipe", type_="swipe")
    local_dirs = [local_direction(item) for item in local]
    actions = doc.get("actions") if isinstance(doc.get("actions"), list) else []

    def vectors(entries):
        return [(round((e.get("end") or e).get("x") - (e.get("start") or e).get("x"), 3),
                 round((e.get("end") or e).get("y") - (e.get("start") or e).get("y"), 3))
                if e.get("start") and e.get("end") else None for e in entries]

    local_vectors = vectors(local)
    action_vectors = vectors(actions)
    checks.check("export session_id matches recording start",
                 doc.get("session_id") == state["session_id"],
                 "export=%s expected=%s" % (doc.get("session_id"), state["session_id"]))
    schema_errors = common.validate_json.validate_document(doc)
    checks.check("export passes recording.schema.json", not schema_errors, str(schema_errors[:3]))

    checks.check("local UIKit log recorded %d swipes in SWIPE zone in expected directions" % count,
                 len(local) == count and local_dirs == expected_dirs,
                 "local=%d directions=%s expected=%s vectors=%s" % (
                     len(local), local_dirs, expected_dirs, local_vectors))
    checks.check("export contains exactly %d swipes from test app A" % count,
                 len(actions) == count
                 and all(a.get("type") == "swipe" and a.get("bundle_id") == state["app"] for a in actions),
                 "actions=%s" % common.summarize_actions(actions))

    action_dirs = [common.swipe_direction(a) for a in actions]
    checks.check("exported swipe directions match expected order",
                 action_dirs == expected_dirs,
                 "exported=%s expected=%s vectors=%s" % (action_dirs, expected_dirs, action_vectors))

    match = common.match_actions_to_local(actions, local)
    checks.check("exported swipes match real UIKit touches 1:1",
                 len(match["pairs"]) == count and not match["unmatched_actions"] and not match["unmatched_local"],
                 "matched=%d unmatched_actions=%d unmatched_local=%d" % (
                     len(match["pairs"]), len(match["unmatched_actions"]), len(match["unmatched_local"])))
    checks.check("start/end coordinate error vs local UIKit <= %.3f" % common.TOL_XY,
                 bool(match["pairs"]) and match["max_dxy"] <= common.TOL_XY,
                 "max_dxy=%.5f" % match["max_dxy"])
    checks.check("duration error vs local UIKit <= %.2fs" % common.TOL_DUR,
                 bool(match["pairs"]) and match["max_ddur"] <= common.TOL_DUR,
                 "max_ddur=%.4fs" % match["max_ddur"])
    checks.check("    timestamp error vs local UIKit <= %.2fs" % common.TOL_TS,
                 bool(match["pairs"]) and match["max_dt"] <= common.TOL_TS,
                 "max_dt=%.4fs" % match["max_dt"])

    paths = [a.get("path") for a in actions]
    path_lengths = [len(p) if isinstance(p, list) else -1 for p in paths]
    checks.check("every exported swipe path contains intermediate points (>= 3 points)",
                 bool(actions) and all(isinstance(p, list) and len(p) >= 3 for p in paths),
                 "path_point_counts=%s" % path_lengths)
    checks.check("exported path starts at start and ends at end",
                 len(paths) == len(actions) and all(
                     endpoints_match(p, a["start"], a["end"]) for a, p in zip(actions, paths)),
                 "endpoints=%s" % [
                     (tuple(round(v, 4) for v in (p[0]["x"], p[0]["y"])), tuple(round(v, 4) for v in (p[-1]["x"], p[-1]["y"])))
                     if isinstance(p, list) and p else None for p in paths])
    checks.check("all path points within normalized screen bounds",
                 len(paths) == len(actions) and all(
                     isinstance(p, list) and all(0.0 <= q["x"] <= 1.0 and 0.0 <= q["y"] <= 1.0 for q in p)
                     for p in paths),
                 "out_of_range=%d" % sum(
                     1 for p in paths if isinstance(p, list) for q in p
                     if not (0.0 <= q["x"] <= 1.0 and 0.0 <= q["y"] <= 1.0)))
    path_times = [a.get("path_t") for a in actions]
    times_ok = len(path_times) == len(actions) and all(
        isinstance(t, list) and isinstance(p, list) and len(t) == len(p) and len(t) >= 2
        for p, t in zip(paths, path_times))
    times_monotonic = True
    for a, t in zip(actions, path_times):
        if not isinstance(t, list) or len(t) < 2:
            times_ok = False
            continue
        if abs(float(t[0])) > 1e-6 or abs(float(t[-1]) - float(a.get("duration", 0))) > 1e-3:
            times_ok = False
        if any(float(t[i]) < float(t[i - 1]) - 1e-9 for i in range(1, len(t))):
            times_monotonic = False
    checks.check("every exported swipe has path_t aligned with path (starts at 0, ends at duration, monotonic)",
                 times_ok and times_monotonic,
                 "lengths=%s first_last=%s" % (
                     [(len(p) if isinstance(p, list) else -1, len(t) if isinstance(t, list) else -1)
                      for p, t in zip(paths, path_times)],
                     [((round(float(t[0]), 4), round(float(t[-1]), 4)) if isinstance(t, list) and len(t) >= 2 else None)
                      for t in path_times]))
    local_paths = [item.get("path") for item in local]
    checks.check("local UIKit log recorded swipe paths",
                 bool(local) and all(isinstance(p, list) and len(p) >= 2 for p in local_paths),
                 "local_path_point_counts=%s" % [len(p) if isinstance(p, list) else -1 for p in local_paths])

    # Trajectory fidelity: exported points vs the real finger polyline recorded
    # by the test app, and vice versa (point-to-polyline, since the local log
    # decimates samples while the plugin keeps them all).
    dev_export, dev_local = [], []
    for pair in match["pairs"]:
        exp_path = pair["action"].get("path")
        loc_path = pair["local"].get("path")
        if isinstance(exp_path, list) and isinstance(loc_path, list) and len(exp_path) >= 2 and len(loc_path) >= 2:
            dev_export.append(directed_polyline_deviation(exp_path, loc_path))
            dev_local.append(directed_polyline_deviation(loc_path, exp_path))
    max_dev_export = max(dev_export) if dev_export else float("inf")
    max_dev_local = max(dev_local) if dev_local else float("inf")
    checks.check("exported trajectory stays on real finger path (max deviation from local polyline <= 0.03)",
                 len(dev_export) == len(match["pairs"]) and len(dev_export) > 0 and max_dev_export <= 0.03,
                 "max_dev=%.5f per_swipe=%s" % (max_dev_export, [round(v, 5) for v in dev_export]))
    checks.check("real finger samples are explained by exported trajectory (local->export <= 0.03)",
                 len(dev_local) == len(match["pairs"]) and len(dev_local) > 0 and max_dev_local <= 0.03,
                 "max_dev=%.5f per_swipe=%s" % (max_dev_local, [round(v, 5) for v in dev_local]))

    # Sampling density: with coalescedTouches the digitizer samples (~120Hz on
    # iPhone X) arrive as one dense path_t timeline instead of one point per
    # display frame / per delta threshold.
    gaps_ms = []
    for a, t in zip(actions, path_times):
        if isinstance(t, list) and len(t) >= 2:
            gaps_ms.append([(float(t[i]) - float(t[i - 1])) * 1000.0 for i in range(1, len(t))])
    medians = [sorted(g)[len(g) // 2] for g in gaps_ms if g]
    max_med = max(medians) if medians else float("inf")
    rates = [round(1000.0 / m, 1) if m > 0 else 0.0 for m in medians]
    checks.check("swipe sampling density: median path_t gap <= 12ms (~>=83Hz) per swipe",
                 len(medians) == len(actions) and medians and max_med <= 12.0,
                 "median_gaps_ms=%s approx_hz=%s" % ([round(m, 1) for m in medians], rates))

    zones = common.expected_zones()
    starts_ok = bool(actions) and all(
        common.point_in_rect(a["start"]["x"], a["start"]["y"], zones["swipe"]) for a in actions)
    checks.check("all swipe start points inside SWIPE zone", starts_ok,
                 "zone=%s starts=%s" % (tuple(round(v, 4) for v in zones["swipe"]),
                                        [(round(a["start"]["x"], 4), round(a["start"]["y"], 4)) for a in actions]))
    ends_ok = bool(actions) and all(
        0.0 <= a["end"]["x"] <= 1.0 and 0.0 <= a["end"]["y"] <= 1.0 for a in actions)
    checks.check("all swipe end points inside screen bounds", ends_ok,
                 str([(round(a["end"]["x"], 4), round(a["end"]["y"], 4)) for a in actions]))
    displacements = [
        math.hypot(a["end"]["x"] - a["start"]["x"], a["end"]["y"] - a["start"]["y"]) for a in actions]
    checks.check("every swipe displacement >= 0.05 (classified as swipe)",
                 bool(displacements) and all(d >= 0.05 for d in displacements),
                 str([round(d, 4) for d in displacements]))
    durations = [float(a.get("duration", 0.0)) for a in actions]
    checks.check("every swipe has positive duration",
                 bool(durations) and all(d > 0.0 for d in durations),
                 str([round(d, 4) for d in durations]))

    timestamps = [float(a.get("timestamp", 0.0)) for a in actions]
    checks.check("action timestamps ascending (event order preserved)",
                 len(timestamps) > 0 and all(timestamps[i] <= timestamps[i + 1] for i in range(len(timestamps) - 1)),
                 str([round(t, 3) for t in timestamps]))
    now = time.time()
    checks.check("action timestamps inside recording window",
                 bool(timestamps) and all((state["started_epoch"] - 2.0) <= t <= (now + 2.0) for t in timestamps),
                 "start_epoch=%.3f now=%.3f" % (state["started_epoch"], now))

    event_ids = [a.get("event_id") for a in actions]
    touch_ids = [a.get("touch_id") for a in actions]
    checks.check("event_id unique and non-empty",
                 bool(actions) and all(event_ids) and len(set(event_ids)) == len(event_ids), str(event_ids))
    checks.check("touch_id unique and non-empty",
                 bool(actions) and all(touch_ids) and len(set(touch_ids)) == len(touch_ids), str(touch_ids))

    local_pids = sorted({item["pid"] for item in local})
    action_pids = sorted({a.get("process_id") for a in actions})
    checks.check("process_id matches test app A pid from local log",
                 bool(local_pids) and all(pid in local_pids for pid in action_pids),
                 "local_pids=%s action_pids=%s" % (local_pids, action_pids))

    shot = common.capture_screenshot("swipe-finish")
    failed = common.record_result(
        TEST_ID, checks,
        logs=[export_path],
        screenshots=[shot["path"]] if shot["ok"] else [],
        notes=[shot["note"]] if shot["note"] else [],
        started_at=started,
        extra={
            "session_id": state["session_id"],
            "expected_directions": expected_dirs,
            "local_directions": local_dirs,
            "exported_directions": action_dirs,
            "exported_displacements": [round(d, 4) for d in displacements],
            "exported_durations": [round(d, 4) for d in durations],
            "path_point_counts": path_lengths,
            "local_path_point_counts": [len(p) if isinstance(p, list) else -1 for p in local_paths],
            "sampling_median_gap_ms": [round(m, 2) for m in medians],
            "sampling_approx_hz": rates,
            "path_deviation_export_to_local": round(max_dev_export, 5) if max_dev_export != float("inf") else None,
            "path_deviation_local_to_export": round(max_dev_local, 5) if max_dev_local != float("inf") else None,
            "max_dt": round(match["max_dt"], 5),
            "max_dxy": round(match["max_dxy"], 5),
            "max_ddur": round(match["max_ddur"], 5),
            "action_summary": common.summarize_actions(actions),
        },
    )
    common.clear_state(STATE_NAME)
    return 1 if failed else 0


def cmd_abort(args):
    common.http_stop()
    common.clear_state(STATE_NAME)
    print("ABORTED swipe test state cleared")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_start = sub.add_parser("start")
    p_start.add_argument("--directions", default="right,left,up")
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
