#!/usr/bin/env python3
"""Convert an IOSRecorder export JSON into an ascript `mouse_actions` list.

Target format (run by ascript's `run_mouse_actions`):
    ['down', x, y]              finger down
    ['move', x, y, ms]          move to (x, y) over ms milliseconds
    ['up', x, y]                finger up
    ['click', x, y, ms]         tap / press-hold at (x, y) for ms milliseconds
    ['sleep', ms]               idle wait

Mapping from IOSRecorder actions:
    click       -> ['click', x, y, hold_ms]          (recorded duration when present,
                                                      else click_ms default)
    long_press  -> ['click', x, y, duration_ms]      (press-hold, like the sample's 2787ms click)
    swipe       -> ['down', p0] + ['move', pi, dti] ... + ['up', pn]
                   where sum(dti) == round(duration*1000) and every move lasts
                   about move_step_ms (default 30ms): 0.4.3+ dense 120Hz path_t is
                   resampled onto ~step boundaries by time interpolation, so replay
                   APIs that execute each move in >= ~30ms keep the original speed;
                   legacy data without path_t is split proportionally by segment length
    pause       -> ignored as an action; sleeps are derived from the timestamps of
                   the real gestures so click hold time is not double counted

Coordinates are derived from the normalized [0,1] values multiplied by the target
screen (default: the export's target_screen pixels, else screen pixels, else
1125x2436 = iPhone X) unless --screen W H is given.

Usage:
    python scripts/convert_to_ascript.py recording.json -o recording_actions.py
    python scripts/convert_to_ascript.py recording.json --screen 1080 2400 --click-ms 80
    python scripts/convert_to_ascript.py recording.json --standalone -o run.py
"""
import argparse
import json
import math
import sys
from pathlib import Path

DEFAULT_SCREEN = (1125, 2436)  # iPhone X
DEFAULT_CLICK_MS = 80
# One replay 'move' command should last about this long. ascript's finger API
# granularity (and the user's own recorded sample) never goes below ~30ms, so
# emitting 8ms moves makes each call take >=30ms and stretches the gesture.
DEFAULT_MOVE_STEP_MS = 30
DEFAULT_MIN_SLEEP_MS = 0

RUNNER_TEMPLATE = """from ascript.android import action
import time

def run_mouse_actions(actions):
    for ac in actions:
        cmd = ac[0]
        if cmd == 'move':
            time.sleep(ac[3]/1000)
            mks.手指_移动(ac[1], ac[2], ac[3])
        elif cmd == 'click':
            mks.手指_点击(ac[1], ac[2], ac[3])
        elif cmd == 'down':
            mks.手指_按下(ac[1], ac[2])
        elif cmd == 'up':
            mks.手指_抬起(ac[1], ac[2])
        elif cmd == 'sleep':
            time.sleep(ac[1]/1000)"""


def _round_half_up(value):
    return int(math.floor(float(value) + 0.5))


def _clamp_int(value, low, high):
    return max(int(low), min(int(high), int(value)))


def _is_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_point(value):
    return isinstance(value, dict) and _is_num(value.get("x")) and _is_num(value.get("y"))


def resolve_screen(doc, screen=None):
    """Return {width, height, source} in pixels for the output coordinates."""
    if screen is not None:
        width, height = int(screen[0]), int(screen[1])
        if width <= 0 or height <= 0:
            raise ValueError("--screen width/height must be positive")
        return {"width": width, "height": height, "source": "cli"}
    for key in ("target_screen", "screen"):
        obj = doc.get(key) if isinstance(doc, dict) else None
        if isinstance(obj, dict):
            width = obj.get("pixels_width")
            height = obj.get("pixels_height")
            if _is_num(width) and _is_num(height) and width > 0 and height > 0:
                return {"width": int(_round_half_up(width)), "height": int(_round_half_up(height)), "source": key}
    return {"width": DEFAULT_SCREEN[0], "height": DEFAULT_SCREEN[1], "source": "default"}


def _norm_to_px(point, screen):
    width, height = screen["width"], screen["height"]
    x = _clamp_int(_round_half_up(_clamp_unit(point["x"]) * width), 0, width - 1)
    y = _clamp_int(_round_half_up(_clamp_unit(point["y"]) * height), 0, height - 1)
    return (x, y)


def _clamp_unit(value):
    return max(0.0, min(1.0, float(value)))


def _raw_px_point(point):
    return (_round_half_up(point["x"]), _round_half_up(point["y"]))


def action_point(action, screen):
    if _is_point({"x": action.get("x"), "y": action.get("y")}):
        return _norm_to_px(action, screen)
    if _is_num(action.get("x_px")) and _is_num(action.get("y_px")):
        return _raw_px_point({"x": action["x_px"], "y": action["y_px"]})
    raise ValueError("action has no usable x/y coordinates")


def swipe_track(action, screen):
    """Return (points_px, times_or_None).

    points_px are integer (x, y) tuples; times is the recorded `path_t` list
    (seconds relative to touch down) aligned with the points, or None for older
    exports that only carry geometry.
    """
    path = action.get("path")
    path_t = action.get("path_t")
    if isinstance(path, list) and len(path) >= 2 and all(_is_point(p) for p in path):
        points = [_norm_to_px(p, screen) for p in path]
        if isinstance(path_t, list) and len(path_t) == len(path) and all(_is_num(v) for v in path_t):
            return points, [float(v) for v in path_t]
        return points, None
    if _is_point(action.get("start")) and _is_point(action.get("end")):
        return [_norm_to_px(action["start"], screen), _norm_to_px(action["end"], screen)], None
    if isinstance(action.get("path_px"), list) and len(action["path_px"]) >= 2 and all(_is_point(p) for p in action["path_px"]):
        points = [_raw_px_point(p) for p in action["path_px"]]
        if isinstance(path_t, list) and len(path_t) == len(points) and all(_is_num(v) for v in path_t):
            return points, [float(v) for v in path_t]
        return points, None
    if _is_point(action.get("start_px")) and _is_point(action.get("end_px")):
        return [_raw_px_point(action["start_px"]), _raw_px_point(action["end_px"])], None
    raise ValueError("swipe has no usable start/end/path coordinates")


def _fit_total_durations(durations, total_ms):
    """Clamp every duration to >= 1ms and make the sum equal total_ms."""
    fitted = [max(1, int(d)) for d in durations]
    diff = int(total_ms) - sum(fitted)
    index = len(fitted) - 1
    while diff != 0 and index >= 0:
        target = max(1, fitted[index] + diff)
        diff -= target - fitted[index]
        fitted[index] = target
        index -= 1
    return fitted


def _durations_from_times(times, total_ms, point_count):
    """Per-segment durations (ms) from recorded relative timestamps."""
    base = times[0]
    cumulative = [max(0, int(_round_half_up((value - base) * 1000.0))) for value in times]
    if point_count >= 2:
        if cumulative[-1] < total_ms:
            cumulative[-1] = total_ms
        for i in range(1, point_count):
            if cumulative[i] < cumulative[i - 1]:
                cumulative[i] = cumulative[i - 1]
        cumulative[-1] = total_ms
    durations = []
    previous = 0
    for i in range(1, point_count):
        durations.append(max(1, cumulative[i] - previous))
        previous = cumulative[i]
    return _fit_total_durations(durations, total_ms)


def _interpolate_track_point(points, times, target_time):
    """Position on the recorded track (px) at `target_time` seconds."""
    if target_time <= times[0]:
        return points[0]
    if target_time >= times[-1]:
        return points[-1]
    lo, hi = 0, len(times) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if times[mid] <= target_time:
            lo = mid
        else:
            hi = mid
    t0, t1 = times[lo], times[hi]
    if t1 <= t0:
        return points[hi]
    f = (target_time - t0) / (t1 - t0)
    x = points[lo][0] + (points[hi][0] - points[lo][0]) * f
    y = points[lo][1] + (points[hi][1] - points[lo][1]) * f
    return (_round_half_up(x), _round_half_up(y))


def _resample_timed_swipe(points, times, total_ms, step_ms):
    """Resample a dense recorded track onto moves of about `step_ms`.

    n = max(1, total_ms // step_ms) moves, evenly spaced in time (t = k*total/n),
    positions interpolated on the recorded path_t timeline. Keeping the moves on
    real time boundaries preserves the original speed profile as spatial spacing
    (fast stretches cover more pixels per move, slow stretches fewer) while
    guaranteeing each emitted move lasts >= step_ms (unless the whole swipe is
    shorter than one step). Durations sum to total_ms exactly; first/last
    positions stay exactly start/end.
    """
    total_ms = max(1, int(total_ms))
    step_ms = max(1, int(step_ms))
    n = max(1, total_ms // step_ms)
    cumulative = [int(_round_half_up(k * total_ms / float(n))) for k in range(1, n + 1)]
    cumulative[-1] = total_ms
    durations = []
    previous = 0
    for c in cumulative:
        durations.append(max(1, c - previous))
        previous = c
    durations = _fit_total_durations(durations, total_ms)
    base_time = times[0]
    out_points = [points[0]]
    for c in cumulative:
        out_points.append(_interpolate_track_point(points, times, base_time + c / 1000.0))
    out_points[-1] = points[-1]
    return out_points, durations


def _dedupe_points(points):
    out = [points[0]]
    for point in points[1:]:
        if point != out[-1]:
            out.append(point)
    return out


def _reduce_points(points, max_segments):
    """Subsample interior points so that len(points)-1 <= max_segments."""
    if len(points) - 1 <= max_segments:
        return points
    count = len(points)
    indexes = []
    for i in range(max_segments + 1):
        idx = _round_half_up(i * (count - 1) / float(max_segments))
        if not indexes or idx != indexes[-1]:
            indexes.append(idx)
    return [points[i] for i in indexes]


def _allocate_durations(lengths, total_ms, min_ms):
    """Split total_ms across segments (>= min_ms each, proportional to length)."""
    count = len(lengths)
    if count == 0:
        return []
    total_ms = max(1, int(total_ms))
    if count == 1:
        return [total_ms if total_ms >= min_ms else total_ms]
    if total_ms < count * min_ms:
        # Should be prevented by _reduce_points; fall back to an even split.
        base = [max(1, total_ms // count)] * count
    else:
        base = [min_ms] * count
    remaining = max(0, total_ms - sum(base))
    weights = [max(float(length), 1e-6) for length in lengths]
    weight_sum = sum(weights)
    raw = [remaining * weight / weight_sum for weight in weights]
    floors = [int(math.floor(value)) for value in raw]
    leftover = remaining - sum(floors)
    order = sorted(range(count), key=lambda i: (raw[i] - floors[i], weights[i]), reverse=True)
    for i in order[:max(0, leftover)]:
        floors[i] += 1
    durations = [base[i] + floors[i] for i in range(count)]
    diff = total_ms - sum(durations)
    if diff != 0:
        durations[-1] = max(1, durations[-1] + diff)
    return durations


def convert_document(doc, screen=None, click_ms=DEFAULT_CLICK_MS,
                     move_step_ms=DEFAULT_MOVE_STEP_MS, min_sleep_ms=DEFAULT_MIN_SLEEP_MS,
                     min_move_ms=None):
    """Convert an export document dict into commands + stats.

    move_step_ms: target duration of each emitted `move` command (default 30ms).
    min_move_ms: deprecated alias for move_step_ms (kept for old callers).

    Returns {"commands": [[...], ...], "stats": {...}}.
    """
    if not isinstance(doc, dict) or not isinstance(doc.get("actions"), list):
        raise ValueError("input is not an IOSRecorder export document (missing actions)")
    screen_info = resolve_screen(doc, screen)
    width, height = screen_info["width"], screen_info["height"]
    click_ms = max(1, int(click_ms))
    if min_move_ms is not None:
        move_step_ms = min_move_ms
    move_step_ms = max(1, int(move_step_ms))
    min_sleep_ms = max(0, int(min_sleep_ms))

    commands = []
    stats = {
        "clicks": 0, "long_presses": 0, "swipes": 0, "pauses_skipped": 0,
        "downs": 0, "moves": 0, "ups": 0, "sleeps": 0,
        "sleep_total_ms": 0, "click_ms_total": 0, "move_ms_total": 0,
        "degenerate_swipes": 0, "timed_swipes": 0, "warnings": [],
        "params": {"click_ms": click_ms, "move_step_ms": move_step_ms, "min_sleep_ms": min_sleep_ms},
    }
    xs = []
    ys = []
    cursor_end_ms = None

    def emit_sleep(gap_ms):
        if gap_ms <= 0 or gap_ms < min_sleep_ms:
            return
        commands.append(["sleep", int(gap_ms)])
        stats["sleeps"] += 1
        stats["sleep_total_ms"] += int(gap_ms)

    for index, action in enumerate(doc["actions"]):
        if not isinstance(action, dict):
            continue
        action_type = action.get("type")
        if action_type == "pause":
            # Gaps are recomputed from timestamps of real gestures so that the
            # click hold time is not counted twice.
            stats["pauses_skipped"] += 1
            continue
        if action_type not in ("click", "long_press", "swipe"):
            stats["warnings"].append("skip unknown action type %r at index %d" % (action_type, index))
            continue
        try:
            start_ms = int(_round_half_up(float(action["timestamp"]) * 1000.0))
        except (KeyError, TypeError, ValueError):
            stats["warnings"].append("skip action without valid timestamp at index %d" % index)
            continue

        if cursor_end_ms is not None:
            emit_sleep(start_ms - cursor_end_ms)

        try:
            if action_type == "click":
                x, y = action_point(action, screen_info)
                held = action.get("duration")
                hold_ms = click_ms
                if _is_num(held) and held >= 0:
                    hold_ms = max(1, int(_round_half_up(float(held) * 1000.0)))
                commands.append(["click", x, y, hold_ms])
                xs.append(x)
                ys.append(y)
                stats["clicks"] += 1
                stats["click_ms_total"] += hold_ms
                cursor_end_ms = start_ms + hold_ms
            elif action_type == "long_press":
                x, y = action_point(action, screen_info)
                duration = float(action.get("duration", 0) or 0)
                press_ms = max(1, int(_round_half_up(duration * 1000.0)))
                commands.append(["click", x, y, press_ms])
                xs.append(x)
                ys.append(y)
                stats["long_presses"] += 1
                stats["click_ms_total"] += press_ms
                cursor_end_ms = start_ms + press_ms
            else:  # swipe
                duration = float(action.get("duration", 0) or 0)
                total_ms = max(1, int(_round_half_up(duration * 1000.0)))
                raw_points, path_times = swipe_track(action, screen_info)
                timed = path_times is not None and len(path_times) == len(raw_points) and len(raw_points) >= 2
                if timed:
                    # 0.4.3+ exports carry per-point timestamps (~120Hz): resample
                    # them onto ~move_step_ms moves so replay keeps real speed.
                    stats["timed_swipes"] += 1
                    points, durations = _resample_timed_swipe(raw_points, path_times, total_ms, move_step_ms)
                else:
                    points = _dedupe_points(raw_points)
                    if len(points) < 2:
                        stats["degenerate_swipes"] += 1
                        press_ms = max(click_ms, total_ms)
                        x, y = points[0]
                        commands.append(["click", x, y, press_ms])
                        xs.append(x)
                        ys.append(y)
                        stats["clicks"] += 1
                        stats["click_ms_total"] += press_ms
                        cursor_end_ms = start_ms + press_ms
                        continue
                    max_segments = max(1, total_ms // move_step_ms)
                    if len(points) - 1 > max_segments:
                        points = _reduce_points(points, max_segments)
                    segment_count = len(points) - 1
                    lengths = [
                        math.hypot(points[i + 1][0] - points[i][0], points[i + 1][1] - points[i][1])
                        for i in range(segment_count)
                    ]
                    durations = _allocate_durations(lengths, total_ms, min(move_step_ms, max(1, total_ms // max(1, segment_count))))
                commands.append(["down", points[0][0], points[0][1]])
                stats["downs"] += 1
                xs.append(points[0][0])
                ys.append(points[0][1])
                for point, dt in zip(points[1:], durations):
                    commands.append(["move", point[0], point[1], int(dt)])
                    stats["moves"] += 1
                    stats["move_ms_total"] += int(dt)
                    xs.append(point[0])
                    ys.append(point[1])
                commands.append(["up", points[-1][0], points[-1][1]])
                stats["ups"] += 1
                stats["swipes"] += 1
                cursor_end_ms = start_ms + sum(int(d) for d in durations)
        except (KeyError, TypeError, ValueError) as exc:
            stats["warnings"].append("skip malformed %s at index %d: %s" % (action_type, index, exc))
            continue

    stats["commands"] = len(commands)
    stats["gestures"] = stats["clicks"] + stats["long_presses"] + stats["swipes"]
    stats["screen"] = screen_info
    stats["x_range"] = [min(xs), max(xs)] if xs else None
    stats["y_range"] = [min(ys), max(ys)] if ys else None
    total_ms = 0
    for command in commands:
        if command[0] == "sleep":
            total_ms += int(command[1])
        elif command[0] in ("click", "move"):
            total_ms += int(command[3])
    stats["total_ms"] = total_ms
    return {"commands": commands, "stats": stats}


def format_python(result, doc=None, source_name="", standalone=False):
    """Render convert_document() output as a Python snippet with mouse_actions."""
    commands = result["commands"]
    stats = result["stats"]
    screen = stats["screen"]
    params = stats["params"]
    lines = ["# Generated by IOSRecorder scripts/convert_to_ascript.py"]
    if source_name:
        lines.append("# source: %s" % source_name)
    if isinstance(doc, dict) and doc.get("session_id"):
        lines.append("# session: %s" % doc.get("session_id"))
    lines.append("# screen: %dx%d (%s)" % (screen["width"], screen["height"], screen["source"]))
    lines.append(
        "# stats: commands=%d gestures=%d (click=%d long_press=%d swipe=%d) moves=%d sleeps=%d total=%dms"
        % (stats["commands"], stats["gestures"], stats["clicks"], stats["long_presses"],
           stats["swipes"], stats["moves"], stats["sleeps"], stats["total_ms"]))
    lines.append(
        "# params: click_ms=%d move_step_ms=%d min_sleep_ms=%d"
        % (params["click_ms"], params["move_step_ms"], params["min_sleep_ms"]))
    for warning in stats["warnings"][:10]:
        lines.append("# warning: %s" % warning)
    lines.append("")
    if standalone:
        lines.append(RUNNER_TEMPLATE)
        lines.append("")
    lines.append("mouse_actions = [")
    for command in commands:
        kind = command[0]
        if kind in ("click", "move"):
            lines.append("    ['%s', %d, %d, %d]," % (kind, command[1], command[2], command[3]))
        elif kind in ("down", "up"):
            lines.append("    ['%s', %d, %d]," % (kind, command[1], command[2]))
        else:
            lines.append("    ['sleep', %d]," % command[1])
    lines.append("]")
    if standalone:
        lines.append("")
        lines.append("run_mouse_actions(mouse_actions)")
    return "\n".join(lines) + "\n"


def summary_line(stats, path=None):
    screen = stats["screen"]
    text = ("ASCRIPT_OK%s screen=%dx%d(%s) commands=%d gestures=%d (click=%d long_press=%d swipe=%d) "
            "moves=%d sleeps=%d total=%dms warnings=%d") % (
        (" file=%s" % path) if path else "",
        screen["width"], screen["height"], screen["source"],
        stats["commands"], stats["gestures"], stats["clicks"], stats["long_presses"], stats["swipes"],
        stats["moves"], stats["sleeps"], stats["total_ms"], len(stats["warnings"]))
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(description="Convert IOSRecorder export JSON to ascript mouse_actions")
    parser.add_argument("input", help="IOSRecorder export JSON file")
    parser.add_argument("-o", "--output", help="output .py file (default: print script to stdout)")
    parser.add_argument("--screen", nargs=2, type=int, metavar=("W", "H"),
                        help="override target screen pixels (default: JSON target_screen / screen / 1125x2436)")
    parser.add_argument("--click-ms", type=int, default=DEFAULT_CLICK_MS,
                        help="hold time in ms for recorded clicks (default %d)" % DEFAULT_CLICK_MS)
    parser.add_argument("--move-step-ms", type=int, default=DEFAULT_MOVE_STEP_MS,
                        help="target duration of each move command in ms (default %d)" % DEFAULT_MOVE_STEP_MS)
    parser.add_argument("--min-move-ms", type=int, default=None,
                        help="deprecated alias for --move-step-ms")
    parser.add_argument("--min-sleep-ms", type=int, default=DEFAULT_MIN_SLEEP_MS,
                        help="drop sleeps shorter than this in ms (default %d)" % DEFAULT_MIN_SLEEP_MS)
    parser.add_argument("--standalone", action="store_true",
                        help="include the run_mouse_actions runner (and run it) in the output")
    parser.add_argument("--quiet", action="store_true", help="do not print the summary line")
    args = parser.parse_args(argv)

    try:
        doc = json.loads(Path(args.input).read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print("ERROR: cannot read JSON %s: %s" % (args.input, exc), file=sys.stderr)
        return 2
    try:
        result = convert_document(doc, screen=args.screen, click_ms=args.click_ms,
                                  move_step_ms=args.move_step_ms, min_sleep_ms=args.min_sleep_ms,
                                  min_move_ms=args.min_move_ms)
    except ValueError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2

    script = format_python(result, doc=doc, source_name=Path(args.input).name, standalone=args.standalone)
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = output_path.with_suffix(output_path.suffix + ".tmp")
        tmp.write_text(script, encoding="utf-8", newline="\n")
        tmp.replace(output_path)
        if not args.quiet:
            print(summary_line(result["stats"], output_path.name))
    else:
        sys.stdout.write(script)
        if not args.quiet:
            print(summary_line(result["stats"]), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
