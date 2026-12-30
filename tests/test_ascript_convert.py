#!/usr/bin/env python3
"""Unit tests for scripts/convert_to_ascript.py (pure offline, no device needed).

Run: python tests/test_ascript_convert.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import convert_to_ascript as conv  # noqa: E402

PASSED = 0
FAILED = 0


def check(name, condition, detail=""):
    global PASSED, FAILED
    ok = bool(condition)
    if ok:
        PASSED += 1
        print("PASS - %s%s" % (name, (" :: " + str(detail)) if detail else ""))
    else:
        FAILED += 1
        print("FAIL - %s :: %s" % (name, detail))
    return ok


def durations_of(commands, kind):
    return [int(c[3]) for c in commands if c[0] == kind]


def basic_doc():
    return {
        "session_id": "session-test",
        "screen": {"points_width": 375, "points_height": 812,
                   "pixels_width": 1125, "pixels_height": 2436, "scale": 3},
        "actions": [
            {"type": "click", "timestamp": 1000.0, "x": 0.5, "y": 0.5, "bundle_id": "a"},
            {"type": "pause", "timestamp": 1000.0, "duration": 0.42, "bundle_id": "a",
             "event_id": "pause-evt-1", "after_event_id": "evt-1"},
            {"type": "long_press", "timestamp": 1000.42, "x": 0.25, "y": 0.25,
             "duration": 1.2, "bundle_id": "a"},
            {"type": "swipe", "timestamp": 1002.0, "duration": 1.0, "bundle_id": "a",
             "start": {"x": 0.1, "y": 0.5}, "end": {"x": 0.9, "y": 0.5},
             "path": [{"x": 0.1, "y": 0.5}, {"x": 0.3, "y": 0.55},
                      {"x": 0.6, "y": 0.48}, {"x": 0.9, "y": 0.5}]},
        ],
    }


def test_basic_mapping():
    result = conv.convert_document(basic_doc(), click_ms=80, min_move_ms=10)
    commands = result["commands"]
    stats = result["stats"]
    check("default screen resolved from screen field", stats["screen"] == {"width": 1125, "height": 2436, "source": "screen"},
          stats["screen"])
    check("command sequence click/sleep/click/sleep/down/moves/up",
          [c[0] for c in commands] == ["click", "sleep", "click", "sleep", "down", "move", "move", "move", "up"],
          [c[0] for c in commands])
    check("click maps normalized 0.5,0.5 to 1125x2436 px (563, 1218) with default hold",
          commands[0] == ["click", 563, 1218, 80], commands[0])
    check("first gap = next start - (click start + click_ms) = 340ms",
          commands[1] == ["sleep", 340], commands[1])
    check("long_press maps to click with recorded duration 1200ms at (281, 609)",
          commands[2] == ["click", 281, 609, 1200], commands[2])
    check("second gap = 1002.0 - (1000.42 + 1.2) = 380ms",
          commands[3] == ["sleep", 380], commands[3])
    check("swipe down/up endpoints match start/end pixels",
          commands[4] == ["down", 113, 1218] and commands[8] == ["up", 1013, 1218],
          (commands[4], commands[8]))
    moves = durations_of(commands, "move")
    check("swipe move durations sum to recorded duration (1000ms) and each >= min_move_ms",
          sum(moves) == 1000 and len(moves) == 3 and all(d >= 10 for d in moves), moves)
    check("pause action is not double counted (only 2 sleeps, not 3)", stats["sleeps"] == 2, stats["sleeps"])
    check("stats counts: 1 click + 1 long_press + 1 swipe, 1 pause skipped",
          (stats["clicks"], stats["long_presses"], stats["swipes"], stats["pauses_skipped"]) == (1, 1, 1, 1),
          (stats["clicks"], stats["long_presses"], stats["swipes"], stats["pauses_skipped"]))
    check("all coordinates inside screen bounds",
          stats["x_range"][0] >= 0 and stats["x_range"][1] < 1125
          and stats["y_range"][0] >= 0 and stats["y_range"][1] < 2436,
          (stats["x_range"], stats["y_range"]))
    check("total_ms equals sum of command durations (80+340+1200+380+1000)",
          stats["total_ms"] == 3000, stats["total_ms"])


def test_screen_override():
    result = conv.convert_document(basic_doc(), screen=(828, 1792))
    commands = result["commands"]
    check("--screen override scales click to 828x1792 (414, 896)",
          commands[0] == ["click", 414, 896, 80] and result["stats"]["screen"]["source"] == "cli",
          commands[0])


def test_target_screen_precedence():
    doc = basic_doc()
    doc["target_screen"] = {"id": "iphone-xr", "label": "iPhone XR",
                            "pixels_width": 828, "pixels_height": 1792}
    result = conv.convert_document(doc)
    check("target_screen wins over screen", result["stats"]["screen"] == {"width": 828, "height": 1792, "source": "target_screen"},
          result["stats"]["screen"])
    check("target_screen scaling applied", result["commands"][0] == ["click", 414, 896, 80], result["commands"][0])


def test_min_sleep_filter():
    result = conv.convert_document(basic_doc(), min_sleep_ms=350)
    sleeps = [c for c in result["commands"] if c[0] == "sleep"]
    check("min_sleep_ms drops 340ms sleep and keeps 380ms", sleeps == [["sleep", 380]], sleeps)


def test_dedupe_and_degenerate():
    doc = {"session_id": "s", "actions": [
        {"type": "swipe", "timestamp": 1.0, "duration": 0.3, "bundle_id": "a",
         "path": [{"x": 0.5, "y": 0.5}, {"x": 0.5, "y": 0.5}, {"x": 0.5, "y": 0.5},
                  {"x": 0.6, "y": 0.5}, {"x": 0.6, "y": 0.5}]},
    ]}
    result = conv.convert_document(doc)
    commands = result["commands"]
    check("duplicate consecutive path points are removed",
          [c[0] for c in commands] == ["down", "move", "up"]
          and sum(durations_of(commands, "move")) == 300, commands)

    degenerate = {"session_id": "s", "actions": [
        {"type": "swipe", "timestamp": 1.0, "duration": 0.25, "bundle_id": "a",
         "path": [{"x": 0.5, "y": 0.5}, {"x": 0.5, "y": 0.5}]},
    ]}
    result = conv.convert_document(degenerate, click_ms=80)
    check("degenerate swipe (all points identical) becomes a click with max(click_ms, duration)",
          result["commands"] == [["click", 563, 1218, 250]] and result["stats"]["degenerate_swipes"] == 1,
          result["commands"])


def test_resample_for_min_move():
    path = [{"x": 0.1 + 0.08 * i, "y": 0.5} for i in range(10)]  # 10 points, 9 segments
    doc = {"session_id": "s", "actions": [
        {"type": "swipe", "timestamp": 1.0, "duration": 0.05, "bundle_id": "a", "path": path},
    ]}
    result = conv.convert_document(doc, move_step_ms=10)
    moves = durations_of(result["commands"], "move")
    up = [c for c in result["commands"] if c[0] == "up"][0]
    check("50ms swipe with 9 segments resampled to 5 moves of 10ms each (step respected)",
          len(moves) == 5 and sum(moves) == 50 and all(d >= 10 for d in moves), moves)
    check("resampled swipe keeps the original end point (x=0.82 -> 923 px)",
          up == ["up", 923, 1218], up)


def test_swipe_without_path():
    doc = {"session_id": "s", "actions": [
        {"type": "swipe", "timestamp": 2.0, "duration": 0.4, "bundle_id": "a",
         "start": {"x": 0.2, "y": 0.4}, "end": {"x": 0.8, "y": 0.6}},
    ]}
    result = conv.convert_document(doc)
    check("swipe without path falls back to start->end single move",
          [c[0] for c in result["commands"]] == ["down", "move", "up"]
          and durations_of(result["commands"], "move") == [400], result["commands"])


def test_click_only_sequence():
    doc = {"session_id": "s", "actions": [
        {"type": "click", "timestamp": 10.0, "x": 0.1, "y": 0.2, "bundle_id": "a"},
        {"type": "click", "timestamp": 10.5, "x": 0.2, "y": 0.3, "bundle_id": "a"},
        {"type": "click", "timestamp": 10.6, "x": 0.3, "y": 0.4, "bundle_id": "a"},
    ]}
    result = conv.convert_document(doc, click_ms=80)
    check("rapid clicks: sleep equals gap minus click hold, zero gap skipped",
          result["commands"] == [
              ["click", 113, 487, 80], ["sleep", 420], ["click", 225, 731, 80],
              ["sleep", 20], ["click", 338, 974, 80]],
          result["commands"])


def test_path_t_and_click_duration():
    doc = {"session_id": "s", "actions": [
        {"type": "click", "timestamp": 1.0, "x": 0.5, "y": 0.5, "duration": 0.137, "bundle_id": "a"},
        {"type": "swipe", "timestamp": 2.0, "duration": 0.2, "bundle_id": "a",
         "start": {"x": 0.1, "y": 0.5}, "end": {"x": 0.7, "y": 0.5},
         "path": [{"x": 0.1, "y": 0.5}, {"x": 0.25, "y": 0.5}, {"x": 0.7, "y": 0.5}],
         "path_t": [0.0, 0.05, 0.2]},
    ]}
    result = conv.convert_document(doc, click_ms=80)
    commands = result["commands"]
    check("recorded click duration (137ms) overrides default click_ms and shortens the following sleep",
          commands[0] == ["click", 563, 1218, 137] and commands[1] == ["sleep", 863],
          (commands[0], commands[1]))
    scripts = conv.convert_document(doc, click_ms=80, move_step_ms=50)
    cmds50 = scripts["commands"]
    check("move_step_ms=50 resamples a 200ms path_t swipe into 4 moves of 50ms",
          durations_of(cmds50, "move") == [50, 50, 50, 50], durations_of(cmds50, "move"))
    check("resampled positions interpolate along the recorded track (50ms->281, 100ms->450, 150ms->619, 200ms->788)",
          cmds50[2:] == [["down", 113, 1218], ["move", 281, 1218, 50], ["move", 450, 1218, 50],
                         ["move", 619, 1218, 50], ["move", 788, 1218, 50], ["up", 788, 1218]],
          cmds50[2:])

    default_cmds = result["commands"]
    default_move_dts = durations_of(default_cmds, "move")
    check("default move_step_ms=30: 200ms swipe -> 6 moves of 33/34ms each >= 30ms, summing 200ms",
          len(default_move_dts) == 6 and sum(default_move_dts) == 200 and all(d >= 30 for d in default_move_dts),
          default_move_dts)
    check("default resample keeps the exact end point and passes through 100ms -> 450px",
          default_cmds[-1] == ["up", 788, 1218] and ["move", 450, 1218, 33] in default_cmds, default_cmds)
    check("timed swipe counted", result["stats"]["timed_swipes"] == 1, result["stats"]["timed_swipes"])
    check("stats params expose move_step_ms", result["stats"]["params"]["move_step_ms"] == 30,
          result["stats"]["params"])

    # fast 120Hz swipe: 25 samples every 8ms over 192ms
    points = [{"x": 0.1 + 0.03 * i, "y": 0.5} for i in range(25)]
    times = [round(0.008 * i, 6) for i in range(25)]
    fast = {"session_id": "s", "actions": [
        {"type": "swipe", "timestamp": 3.0, "duration": 0.192, "bundle_id": "a",
         "start": points[0], "end": points[-1], "path": points, "path_t": times},
    ]}
    fast_result = conv.convert_document(fast)
    fast_moves = durations_of(fast_result["commands"], "move")
    fast_x = [c[1] for c in fast_result["commands"] if c[0] == "move"]
    fast_dx = [fast_x[i] - fast_x[i - 1] for i in range(1, len(fast_x))]
    check("fast 8ms-interval swipe (192ms) resampled to 6 moves of 32ms each (no 8ms moves emitted)",
          len(fast_moves) == 6 and all(d == 32 for d in fast_moves) and sum(fast_moves) == 192, fast_moves)
    check("uniform-speed swipe keeps uniform pixel steps after resampling (speed preserved as spacing)",
          len(fast_dx) == 5 and max(fast_dx) - min(fast_dx) <= 2, (fast_x, fast_dx))
    check("resampled fast swipe keeps the exact end point",
          fast_result["commands"][-1] == ["up", 923, 1218], fast_result["commands"][-1])

    fast_step10 = conv.convert_document(fast, move_step_ms=10)
    moves10 = durations_of(fast_step10["commands"], "move")
    check("move_step_ms=10 gives 19 moves of 10-11ms (configurable step)",
          len(moves10) == 19 and sum(moves10) == 192 and all(d >= 10 for d in moves10), moves10[:6])
    fast_step60 = conv.convert_document(fast, move_step_ms=60)
    moves60 = durations_of(fast_step60["commands"], "move")
    check("move_step_ms=60 gives 3 moves of 64ms (configurable step)",
          len(moves60) == 3 and sum(moves60) == 192 and all(d >= 60 for d in moves60), moves60)

    # variable speed: first half slow, second half fast -> pixel spacing reflects it
    var_points = [{"x": 0.1 + (0.1 if i <= 12 else 0.1 + (i - 12) * 0.06), "y": 0.5} for i in range(21)]
    var_times = [round(0.02 * i, 6) for i in range(21)]  # 400ms total
    var = {"session_id": "s", "actions": [
        {"type": "swipe", "timestamp": 4.0, "duration": 0.4, "bundle_id": "a",
         "start": var_points[0], "end": var_points[-1], "path": var_points, "path_t": var_times},
    ]}
    var_result = conv.convert_document(var)  # 400//30 = 13 moves
    var_moves = [c for c in var_result["commands"] if c[0] == "move"]
    var_dts = [c[3] for c in var_moves]
    step_x = [var_moves[i][1] - var_moves[i - 1][1] for i in range(1, len(var_moves))]
    check("variable-speed swipe: 400ms -> 13 moves each >= 30ms summing 400ms",
          len(var_dts) == 13 and sum(var_dts) == 400 and all(d >= 30 for d in var_dts), var_dts)
    check("variable-speed swipe: later fast stretch moves farther per step than the slow start (speed preserved)",
          max(step_x[-6:]) > max(step_x[:6]) * 1.5, step_x)

    # path_t length mismatch: fall back to proportional split (old behaviour)
    mismatch = {"session_id": "s", "actions": [
        {"type": "swipe", "timestamp": 3.0, "duration": 0.2, "bundle_id": "a",
         "start": {"x": 0.1, "y": 0.5}, "end": {"x": 0.9, "y": 0.5},
         "path": [{"x": 0.1, "y": 0.5}, {"x": 0.9, "y": 0.5}], "path_t": [0.0, 0.1, 0.2]},
    ]}
    mm = conv.convert_document(mismatch)
    check("path_t with wrong length is ignored (falls back to proportional split)",
          mm["stats"]["timed_swipes"] == 0 and durations_of(mm["commands"], "move") == [200], mm["commands"])


def test_format_and_syntax():
    for standalone in (False, True):
        result = conv.convert_document(basic_doc())
        script = conv.format_python(result, doc=basic_doc(), source_name="unit.json", standalone=standalone)
        try:
            compile(script, "generated.py", "exec")
            ok = True
            err = ""
        except SyntaxError as exc:
            ok = False
            err = str(exc)
        check("generated script compiles (standalone=%s) and defines mouse_actions" % standalone,
              ok and "mouse_actions = [" in script and ("def run_mouse_actions" in script) == standalone, err)
        if not standalone and "def run_mouse_actions" in script:
            check("non-standalone script has no runner", False, "runner present")


def test_real_exports():
    pause_export = ROOT / "logs" / "tests" / "console-pause-export.json"
    if pause_export.exists():
        doc = json.loads(pause_export.read_text(encoding="utf-8"))
        result = conv.convert_document(doc)
        stats = result["stats"]
        clicks_in = sum(1 for a in doc["actions"] if a.get("type") == "click")
        pauses_in = sum(1 for a in doc["actions"] if a.get("type") == "pause")
        check("real pause export: every click becomes click command, every pause becomes sleep",
              stats["clicks"] == clicks_in and stats["sleeps"] == pauses_in and stats["warnings"] == [],
              (stats["clicks"], clicks_in, stats["sleeps"], pauses_in, stats["warnings"]))
        script = conv.format_python(result, doc=doc, source_name=pause_export.name, standalone=True)
        try:
            compile(script, "generated.py", "exec")
            ok = True
        except SyntaxError:
            ok = False
        check("real pause export script compiles", ok)
    else:
        print("SKIP - logs/tests/console-pause-export.json not present")

    swipe_export = ROOT / "logs" / "tests" / "swipe-export.json"
    if swipe_export.exists():
        doc = json.loads(swipe_export.read_text(encoding="utf-8"))
        result = conv.convert_document(doc)
        commands = result["commands"]
        stats = result["stats"]
        swipes_in = [a for a in doc["actions"] if a.get("type") == "swipe"]
        expected_ms = sum(int(round(float(a.get("duration", 0)) * 1000)) for a in swipes_in)
        check("real swipe export: every swipe -> down/up pair and move durations match recorded total",
              stats["swipes"] == len(swipes_in) and stats["downs"] == len(swipes_in)
              and stats["ups"] == len(swipes_in)
              and sum(durations_of(commands, "move")) == expected_ms and stats["warnings"] == [],
              (stats["swipes"], len(swipes_in), sum(durations_of(commands, "move")), expected_ms))
        move_dts = durations_of(commands, "move")
        per_swipe = [int(round(float(a.get("duration", 0)) * 1000)) for a in swipes_in]
        check("real 0.4.3 swipe export: default 30ms step -> moves per swipe ~= duration//30, none below 30ms, sums exact",
              stats["moves"] == sum(ms // 30 for ms in per_swipe) and all(d >= 30 for d in move_dts)
              and sum(move_dts) == expected_ms,
              (stats["moves"], expected_ms, [ms // 30 for ms in per_swipe]))
        check("real swipe export: all coordinates within 1125x2436",
              stats["x_range"][0] >= 0 and stats["x_range"][1] < 1125
              and stats["y_range"][0] >= 0 and stats["y_range"][1] < 2436,
              (stats["x_range"], stats["y_range"]))
        result_xr = conv.convert_document(doc, screen=(828, 1792))
        check("real swipe export at 828x1792 stays inside bounds",
              result_xr["stats"]["x_range"][1] < 828 and result_xr["stats"]["y_range"][1] < 1792,
              (result_xr["stats"]["x_range"], result_xr["stats"]["y_range"]))
    else:
        print("SKIP - logs/tests/swipe-export.json not present")


def main():
    test_basic_mapping()
    test_screen_override()
    test_target_screen_precedence()
    test_min_sleep_filter()
    test_dedupe_and_degenerate()
    test_resample_for_min_move()
    test_swipe_without_path()
    test_click_only_sequence()
    test_path_t_and_click_duration()
    test_format_and_syntax()
    test_real_exports()
    print("SUMMARY: passed=%d failed=%d" % (PASSED, FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
