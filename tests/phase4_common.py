"""Shared helpers for IOSRecorder phase 4 on-device tests.

Device access only goes through the USB iproxy forwards:
  - SSH  root@127.0.0.1:2222 using ~/.ssh/iosrecorder_ed25519
  - HTTP 127.0.0.1:18080 (IOSRecorder HTTP service in SpringBoard)

Every test records its result as a part under reports/parts/<id>.json and the
aggregated report (reports/test-report.json / .txt) is rebuilt immediately.
"""
import datetime
import hashlib
import json
import os
import re
import shutil
import socket
import string
import subprocess
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import validate_json  # noqa: E402

REPORTS = ROOT / "reports"
PARTS_DIR = REPORTS / "parts"
SCREENSHOTS_DIR = REPORTS / "screenshots"
LOGS_DIR = ROOT / "logs" / "tests"
STATE_DIR = LOGS_DIR / "state"


def _locate_iproxy_dir():
    r"""Find the libimobiledevice/iproxy directory without hard-coding a machine.

    Order: $IOSRECORDER_TOOLS/iproxy, iproxy on PATH, then a ``tools`` folder on
    any drive root (e.g. <drive>:\tools\iproxy). Returns a Path (may not exist
    when the tools are only on PATH)."""
    tools = os.environ.get("IOSRECORDER_TOOLS")
    if tools:
        cand = Path(tools) / "iproxy"
        if cand.exists():
            return cand
    on_path = shutil.which("iproxy")
    if on_path:
        return Path(on_path).parent
    for letter in string.ascii_uppercase:
        cand = Path("%s:/tools/iproxy" % letter)
        if cand.exists():
            return cand
    return Path("tools") / "iproxy"


IPROXY_DIR = _locate_iproxy_dir()

BASE_URL = "http://127.0.0.1:18080"
SSH_HOST = "127.0.0.1"
SSH_PORT = 2222
SSH_USER = "root"
SSH_KEY = Path.home() / ".ssh" / "iosrecorder_ed25519"
KNOWN_HOSTS = Path.home() / ".ssh" / "known_hosts"

PKG = "com.hexy.iosrecorder"
TESTAPPS_PKG = "com.hexy.iosrecorder.testapps"
TESTAPP_A = "com.hexy.recorder.testapp.a"
TESTAPP_B = "com.hexy.recorder.testapp.b"
TESTAPP_A_NAME = "RecorderTestA"
TESTAPP_B_NAME = "RecorderTestB"
APP_A_PATH = "/var/jb/Applications/RecorderTestA.app"
APP_B_PATH = "/var/jb/Applications/RecorderTestB.app"
DATA_DIR = "/var/mobile/Library/IOSRecorder"
TESTAPP_LOG = DATA_DIR + "/testapp.log"

TEST_ORDER = [
    "device_connection",
    "installation",
    "injection",
    "http_health",
    "record_start",
    "export",
    "click",
    "swipe",
    "long_swipe",
    "long_press",
    "cross_app",
    "abnormal_exit",
    "long_recording",
    "http_automation",
]
TEST_TITLES = {
    "device_connection": "Device connection (USB, iproxy, SSH, HTTP)",
    "installation": "DEB installation and test app registration",
    "injection": "Tweak injection (SpringBoard + test apps)",
    "http_health": "HTTP /health",
    "record_start": "HTTP /record/start lifecycle",
    "export": "HTTP /record/export schema",
    "click": "Real touch: click on test app",
    "swipe": "Real touch: swipe on test app",
    "long_swipe": "Real touch: long swipe >10s (>1024 path points, IPC 512KB buffer)",
    "long_press": "Real touch: long press on test app",
    "cross_app": "Real touch: cross-app aggregation (Test A + Test B)",
    "abnormal_exit": "Abnormal exit: test app killed during recording",
    "long_recording": "Long recording session stability",
    "http_automation": "Full HTTP automation suite (scripts/test_http.py)",
}

TOL_TS = 0.25
TOL_XY = 0.015
TOL_DUR = 0.10
ZONE_TOLERANCE = 0.012

# Test app geometry mirrored from TestApps/Shared/RootViewController.m for the
# device under test (iPhone10,3 / 375x812 pt, portrait, safe areas 44/34).
SCREEN_W = 375.0
SCREEN_H = 812.0
SAFE_TOP = 44.0
SAFE_BOTTOM = 34.0


def rel(path):
    path = Path(path)
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


# --------------------------------------------------------------------------
# Process / tool helpers
# --------------------------------------------------------------------------

def find_tool(name):
    for ext in (".exe", ""):
        cand = IPROXY_DIR / (name + ext)
        if cand.exists():
            return cand
    return shutil.which(name)


def run_cmd(args, timeout=30, input_text=None):
    proc = subprocess.run(
        [str(a) for a in args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        input=input_text,
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def ssh_cmd(cmd, timeout=40):
    args = [
        "ssh",
        "-i", str(SSH_KEY),
        "-p", str(SSH_PORT),
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "UserKnownHostsFile=" + str(KNOWN_HOSTS),
        "-o", "ConnectTimeout=8",
        "%s@%s" % (SSH_USER, SSH_HOST),
        cmd,
    ]
    rc, out, err = run_cmd(args, timeout=timeout)
    return rc, out.strip(), err.strip()


def tcp_open(port, timeout=1.5):
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect(("127.0.0.1", int(port)))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def get_udid():
    tool = find_tool("idevice_id")
    if not tool:
        return ""
    rc, out, _ = run_cmd([tool, "-l"], timeout=10)
    if rc == 0:
        for line in out.splitlines():
            if line.strip():
                return line.strip()
    return ""


# --------------------------------------------------------------------------
# HTTP client
# --------------------------------------------------------------------------

_session = requests.Session()
_session.trust_env = False


def http_request(method, path, timeout=10, **kwargs):
    resp = _session.request(method, BASE_URL + path, timeout=timeout, **kwargs)
    try:
        payload = resp.json()
    except ValueError:
        payload = None
    return resp, payload


def http_health():
    return http_request("GET", "/health")


KEEPER_STATE = STATE_DIR / "lease_keeper.json"
KEEPER_READY = STATE_DIR / "lease_keeper.ready"
KEEPER_STOP = STATE_DIR / "lease_keeper.stop"
KEEPER_CLIENT_ID = "phase4-tests"


class _LeaseShim:
    """Stands in for a ControlLease whose connection lives in the keeper process."""

    def __init__(self, client_id):
        self.client_id = client_id
        self.connected = True
        self.last_error = ""

    def stop(self):
        pass


def _pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_keeper_state():
    try:
        return json.loads(KEEPER_STATE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def ensure_control_lease(timeout=10.0):
    """Makes sure a control-channel lease is held on the device (port 18082).

    Interactive tests run `start` and `finish` as separate processes, while the
    device discards a recording as soon as its control client disappears. The
    lease therefore lives in a detached keeper process (scripts/control_lease_keeper.py)
    that survives between commands and is stopped when a test records its result.
    """
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state = _read_keeper_state()
    if state and _pid_alive(state.get("pid")) and KEEPER_READY.exists():
        return _LeaseShim(state.get("client_id") or KEEPER_CLIENT_ID)

    for stale in (KEEPER_READY, KEEPER_STOP):
        try:
            stale.unlink()
        except OSError:
            pass
    keeper_script = ROOT / "scripts" / "control_lease_keeper.py"
    proc = subprocess.Popen(
        [sys.executable, str(keeper_script), KEEPER_CLIENT_ID, str(KEEPER_READY), str(KEEPER_STOP)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    KEEPER_STATE.write_text(json.dumps({"pid": proc.pid, "client_id": KEEPER_CLIENT_ID,
                                        "started": time.time()}), encoding="utf-8")
    deadline = time.time() + timeout
    while time.time() < deadline:
        if KEEPER_READY.exists():
            return _LeaseShim(KEEPER_CLIENT_ID)
        if proc.poll() is not None:
            break
        time.sleep(0.05)
    raise RuntimeError("control lease 18082 not connected: keeper did not become ready in %.1fs" % timeout)


def stop_lease_keeper():
    """Stops the background lease keeper (called when a test finishes)."""
    state = _read_keeper_state()
    pid = state.get("pid") if state else None
    if pid and _pid_alive(pid):
        try:
            os.kill(int(pid), 15)
        except OSError:
            pass
    for path in (KEEPER_STATE, KEEPER_READY, KEEPER_STOP):
        try:
            path.unlink()
        except OSError:
            pass


def http_start(events=None, idle_timeout_s=0, max_duration_s=0, max_actions=0, **extra):
    """Starts a recording through the device HTTP API with the active control
    lease. Guardrails default to disabled for deterministic tests; pass
    idle_timeout_s=30 etc. explicitly when testing them."""
    if events is None:
        events = ["click", "swipe", "long_press"]
    lease = ensure_control_lease()
    payload = {"scope": "all", "events": list(events), "client_id": lease.client_id,
               "idle_timeout_s": idle_timeout_s, "max_duration_s": max_duration_s,
               "max_actions": max_actions}
    payload.update(extra)
    return http_request("POST", "/record/start", json=payload)


def http_stop():
    return http_request("POST", "/record/stop")


def http_status():
    return http_request("GET", "/record/status")


def http_export():
    return http_request("GET", "/record/export")


# --------------------------------------------------------------------------
# Device interactions
# --------------------------------------------------------------------------

def launch_app(bundle_id, wait=2.2):
    rc, out, err = ssh_cmd("uiopen --bundleid %s" % bundle_id)
    if wait:
        time.sleep(wait)
    return rc, out, err


def kill_test_apps(wait=0.6):
    ssh_cmd("killall -9 %s %s 2>/dev/null; true" % (TESTAPP_A_NAME, TESTAPP_B_NAME), timeout=15)
    if wait:
        time.sleep(wait)


def parse_local_line(line):
    fields = {}
    for part in line.split("|"):
        if "=" in part:
            key, value = part.split("=", 1)
            fields[key] = value
    if "ts" not in fields or "start" not in fields:
        return None
    try:
        sx, sy = fields["start"].split(",")
        ex, ey = fields["end"].split(",")
        path = []
        if fields.get("path"):
            for token in fields["path"].split(";"):
                if "," in token:
                    px, py = token.split(",", 1)
                    path.append({"x": float(px), "y": float(py)})
        return {
            "ts": float(fields["ts"]),
            "bundle": fields.get("bundle", ""),
            "pid": int(fields.get("pid", "0")),
            "test": int(fields.get("test", "0")),
            "zone": fields.get("zone", "none"),
            "type": fields.get("type", "unknown"),
            "start": {"x": float(sx), "y": float(sy)},
            "end": {"x": float(ex), "y": float(ey)},
            "path": path,
            "dur": float(fields.get("dur", "0")),
            "disp": float(fields.get("disp", "0")),
            "moves": int(fields.get("moves", "0")),
            "raw": line,
        }
    except (ValueError, IndexError):
        return None


def read_local_log(include_cancel=False):
    """Reads the test apps' UIKit touch ground-truth log (shared path first,
    then per-app sandbox containers as a fallback)."""
    cmd = (
        'if [ -f %s ]; then cat %s; else '
        'find /var/mobile/Containers/Data/Application -maxdepth 4 -name testapp.log -exec cat {} + 2>/dev/null; fi'
    ) % (TESTAPP_LOG, TESTAPP_LOG)
    rc, out, err = ssh_cmd(cmd)
    lines = [line.strip() for line in out.splitlines() if line.strip().startswith("ts=")]
    if rc != 0 and not lines:
        # Do NOT silently return [] here: an unreachable SSH tunnel used to make
        # tests report "local=0 gestures" as a product failure.
        raise RuntimeError("cannot read device local touch log (ssh rc=%s): %s" % (rc, (err or "no output")[:160]))
    seen = set()
    entries = []
    for line in lines:
        if line in seen:
            continue
        seen.add(line)
        parsed = parse_local_line(line)
        if parsed is None:
            continue
        if parsed["type"] == "cancel" and not include_cancel:
            continue
        entries.append(parsed)
    entries.sort(key=lambda e: (e["ts"], e["pid"]))
    return entries


def local_gestures(entries, since_index=0, bundle=None, zone=None, type_=None):
    result = []
    for item in entries[since_index:]:
        if bundle is not None and item["bundle"] != bundle:
            continue
        if zone is not None and item["zone"] != zone:
            continue
        if type_ is not None and item["type"] != type_:
            continue
        result.append(item)
    return result


# --------------------------------------------------------------------------
# Geometry helpers
# --------------------------------------------------------------------------

def expected_zones(screen_w=SCREEN_W, screen_h=SCREEN_H, safe_top=SAFE_TOP, safe_bottom=SAFE_BOTTOM):
    header_top = safe_top + 6.0
    header_height = 118.0
    gap = 10.0
    side = 10.0
    footer = 50.0
    zones_top = header_top + header_height + 6.0
    zones_bottom = screen_h - safe_bottom - footer
    zone_height = (zones_bottom - zones_top - 2.0 * gap) / 3.0
    zone_width = screen_w - 2.0 * side

    def rect(top):
        return (
            side / screen_w,
            top / screen_h,
            (side + zone_width) / screen_w,
            (top + zone_height) / screen_h,
        )

    return {
        "tap": rect(zones_top),
        "swipe": rect(zones_top + zone_height + gap),
        "long_press": rect(zones_top + 2.0 * (zone_height + gap)),
    }


def point_in_rect(x, y, rect, tolerance=ZONE_TOLERANCE):
    x0, y0, x1, y1 = rect
    return (x0 - tolerance) <= x <= (x1 + tolerance) and (y0 - tolerance) <= y <= (y1 + tolerance)


def swipe_direction(action):
    dx = action["end"]["x"] - action["start"]["x"]
    dy = action["end"]["y"] - action["start"]["y"]
    if abs(dx) >= abs(dy):
        return "right" if dx > 0 else "left"
    return "down" if dy > 0 else "up"


# --------------------------------------------------------------------------
# Matching exported actions against local UIKit ground truth
# --------------------------------------------------------------------------

def _local_for_action(action_type, loc):
    if action_type == "swipe":
        return loc["start"], loc["end"]
    return {"x": loc["start"]["x"], "y": loc["start"]["y"]}, None


def _deltas(action, loc):
    action_type = action.get("type")
    if action_type != loc["type"]:
        return None
    if action.get("bundle_id") != loc["bundle"]:
        return None
    dt = abs(float(action.get("timestamp", 0.0)) - loc["ts"])
    if dt > TOL_TS:
        return None
    if action_type == "swipe":
        ds = max(
            abs(float(action["start"]["x"]) - loc["start"]["x"]),
            abs(float(action["start"]["y"]) - loc["start"]["y"]),
        )
        de = max(
            abs(float(action["end"]["x"]) - loc["end"]["x"]),
            abs(float(action["end"]["y"]) - loc["end"]["y"]),
        )
        dxy = max(ds, de)
    else:
        dxy = max(
            abs(float(action["x"]) - loc["start"]["x"]),
            abs(float(action["y"]) - loc["start"]["y"]),
        )
    if dxy > TOL_XY:
        return None
    dd = 0.0
    if action_type in ("swipe", "long_press") and "duration" in action:
        dd = abs(float(action["duration"]) - loc["dur"])
        if dd > TOL_DUR:
            return None
    return {"dt": dt, "dxy": dxy, "ddur": dd}


def match_actions_to_local(actions, local_entries):
    """Greedy 1:1 match of exported actions to local UIKit ground truth.

    Returns dict with pairs [{action, local, deltas}], unmatched_actions,
    unmatched_local and max deltas.
    """
    used = set()
    pairs = []
    unmatched_actions = []
    for action in actions:
        best_index = None
        best_deltas = None
        best_score = None
        for index, loc in enumerate(local_entries):
            if index in used:
                continue
            deltas = _deltas(action, loc)
            if deltas is None:
                continue
            score = deltas["dt"] + deltas["dxy"] * 10.0 + deltas["ddur"]
            if best_score is None or score < best_score:
                best_score = score
                best_index = index
                best_deltas = deltas
        if best_index is None:
            unmatched_actions.append(action)
            continue
        used.add(best_index)
        pairs.append({"action": action, "local": local_entries[best_index], "deltas": best_deltas})
    unmatched_local = [loc for index, loc in enumerate(local_entries) if index not in used]
    max_dt = max((p["deltas"]["dt"] for p in pairs), default=0.0)
    max_dxy = max((p["deltas"]["dxy"] for p in pairs), default=0.0)
    max_ddur = max((p["deltas"]["ddur"] for p in pairs), default=0.0)
    return {
        "pairs": pairs,
        "unmatched_actions": unmatched_actions,
        "unmatched_local": unmatched_local,
        "max_dt": max_dt,
        "max_dxy": max_dxy,
        "max_ddur": max_ddur,
    }


def summarize_actions(actions):
    counts = {}
    for action in actions:
        key = "%s/%s" % (action.get("bundle_id", "?"), action.get("type", "?"))
        counts[key] = counts.get(key, 0) + 1
    return counts


# --------------------------------------------------------------------------
# Evidence: state, logs, screenshots
# --------------------------------------------------------------------------

def state_path(name):
    return STATE_DIR / (name + ".json")


def save_state(name, data):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state_path(name).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def load_state(name):
    path = state_path(name)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def clear_state(name):
    path = state_path(name)
    if path.exists():
        path.unlink()


def save_json_log(name, data):
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    path = LOGS_DIR / name
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return rel(path)


def capture_screenshot(name):
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    tool = find_tool("idevicescreenshot")
    out = SCREENSHOTS_DIR / (name + ".png")
    if out.exists():
        out.unlink()
    if tool:
        udid = get_udid()
        args = [tool] + (["-u", udid] if udid else []) + [out]
        rc, so, se = run_cmd(args, timeout=15)
        if rc == 0 and out.exists() and out.stat().st_size > 0:
            return {"path": rel(out), "ok": True, "note": ""}
        note = "%s: idevicescreenshot unavailable (rc=%d, %s)" % (name, rc, (se or so).strip()[:160])
    else:
        note = "%s: idevicescreenshot not found" % name
    with (SCREENSHOTS_DIR / "UNAVAILABLE.txt").open("a", encoding="utf-8") as fh:
        fh.write(note + "\n")
    return {"path": None, "ok": False, "note": note}


# --------------------------------------------------------------------------
# Report generation
# --------------------------------------------------------------------------

class Checks:
    def __init__(self):
        self.items = []

    def check(self, name, ok, detail=""):
        ok = bool(ok)
        detail = "" if detail is None else str(detail)
        self.items.append({"name": name, "ok": ok, "detail": detail})
        line = ("PASS" if ok else "FAIL") + " - " + name
        if detail and (not ok or len(detail) <= 160):
            line += " :: " + detail[:400]
        print(line)
        return ok

    @property
    def failed(self):
        return [c for c in self.items if not c["ok"]]


def redact_udid(value):
    """Stable pseudonym for a device UDID: the same device always maps to the
    same short id, but the UDID itself is never written into reports or docs."""
    value = str(value or "").strip()
    if not value:
        return "unknown"
    digest = hashlib.sha256(("iosrecorder-device:" + value).encode("utf-8")).hexdigest()[:8]
    return "device-" + digest


def mask_home_path(text):
    r"""Replace a Windows user profile prefix (C:\Users\<name>) with ~."""
    return re.sub(r"(?i)\b[A-Za-z]:\\Users\\[^\\\s\"']+", "~", str(text))


def gather_device_info():
    info = {
        "udid": redact_udid(get_udid()),
        "model": "unknown",
        "ios_version": "unknown",
        "ios_build": "unknown",
        "arch": "unknown",
        "jailbreak": "unknown",
    }
    rc, out, _ = ssh_cmd("sw_vers", timeout=20)
    if rc == 0:
        for line in out.splitlines():
            if ":" not in line:
                continue
            key, value = [part.strip() for part in line.split(":", 1)]
            if key == "ProductVersion":
                info["ios_version"] = value
            elif key == "BuildVersion":
                info["ios_build"] = value
    rc, out, _ = ssh_cmd("uname -m", timeout=20)
    if rc == 0 and out.strip():
        info["model"] = out.strip()
    rc, out, _ = ssh_cmd("dpkg --print-architecture 2>/dev/null || true", timeout=20)
    if rc == 0 and out.strip():
        info["arch"] = out.strip()
    rc, out, _ = ssh_cmd("test -d /var/jb && echo rootless", timeout=20)
    if rc == 0 and "rootless" in out:
        info["jailbreak"] = "Dopamine rootless (/var/jb)"
    return info


def get_plugin_version():
    rc, out, _ = ssh_cmd("dpkg-query -W -f='${Version}' %s 2>/dev/null || true" % PKG, timeout=20)
    if rc == 0 and out.strip():
        return out.strip()
    return "unknown"


def _normalize_build_info(data, path):
    test_apps = data.get("test_apps") if isinstance(data.get("test_apps"), dict) else {}
    return {
        "run_id": str(data.get("run_id", "")),
        "commit": str(data.get("commit", "")),
        "version": str(data.get("version", "")),
        "artifact": str(data.get("artifact", "")),
        "artifact_sha256": str(data.get("artifact_sha256", "")),
        "test_apps_artifact": str(test_apps.get("artifact", "")),
        "test_apps_version": str(test_apps.get("version", "")),
        "build_time": str(data.get("build_time", "")),
        "path": rel(path),
    }


def find_latest_build_info():
    """Build info of the artifact that was actually installed last.

    Prefers the build referenced by the newest logs/install/install-*.log so
    later script-only builds in artifacts/ do not change the reported commit.
    Falls back to the newest downloaded artifact when no install log exists.
    """
    install_dir = ROOT / "logs" / "install"
    if install_dir.exists():
        logs = sorted(install_dir.glob("install-*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        for log in logs:
            try:
                text = log.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            match = re.search(r"artifacts[\\/]+(\d+)[\\/]", text)
            if not match:
                continue
            run_id = match.group(1)
            for path in (ROOT / "artifacts" / run_id).glob("*/build-info.json"):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(data, dict):
                    return _normalize_build_info(data, path)

    candidates = []
    artifacts = ROOT / "artifacts"
    if not artifacts.exists():
        return None
    for path in artifacts.glob("*/*/build-info.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        try:
            run_id = int(str(data.get("run_id") or path.parents[1].name))
        except ValueError:
            run_id = 0
        candidates.append((run_id, path.stat().st_mtime, path, data))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    _, _, path, data = candidates[-1]
    return _normalize_build_info(data, path)


def rebuild_report():
    PARTS_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS.mkdir(parents=True, exist_ok=True)
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)

    parts = {}
    for path in sorted(PARTS_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        parts[data.get("id", path.stem)] = data

    order = [t for t in TEST_ORDER if t in parts] + [t for t in sorted(parts) if t not in TEST_ORDER]
    tests = [parts[t] for t in order]
    pending = [t for t in TEST_ORDER if t not in parts]

    device = gather_device_info()
    version = get_plugin_version()
    build = find_latest_build_info() or {}

    # Keep previously recorded evidence if the device is temporarily unreachable
    # or an artifact is missing while regenerating the report.
    previous = {}
    prev_path = REPORTS / "test-report.json"
    if prev_path.exists():
        try:
            previous = json.loads(prev_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            previous = {}
    prev_device = previous.get("device") or {}
    for key, value in list(device.items()):
        if value in ("", "unknown", None) and prev_device.get(key) not in ("", "unknown", None):
            device[key] = prev_device[key]
    prev_plugin = previous.get("plugin") or {}
    if version in ("", "unknown") and prev_plugin.get("version") not in ("", "unknown", None):
        version = prev_plugin["version"]

    def pick(new_value, prev_key):
        if new_value in ("", "unknown", None) and prev_plugin.get(prev_key) not in ("", "unknown", None):
            return prev_plugin[prev_key]
        return new_value if new_value not in (None, "") else "unknown"

    plugin_info = {
        "package": PKG,
        "version": version,
        "build_commit": pick(build.get("commit"), "build_commit"),
        "build_run_id": pick(build.get("run_id"), "build_run_id"),
        "build_time": pick(build.get("build_time"), "build_time"),
        "artifact": pick(build.get("artifact"), "artifact"),
        "artifact_sha256": pick(build.get("artifact_sha256"), "artifact_sha256"),
        "test_apps_package": TESTAPPS_PKG,
        "test_apps_version": pick(build.get("test_apps_version"), "test_apps_version"),
    }

    checks_total = sum(t.get("checks_total", 0) for t in tests)
    checks_passed = sum(t.get("checks_passed", 0) for t in tests)
    checks_failed = sum(t.get("checks_failed", 0) for t in tests)
    passed_tests = [t["id"] for t in tests if t.get("status") == "passed"]
    failed_tests = [t["id"] for t in tests if t.get("status") == "failed"]
    skipped_tests = [t["id"] for t in tests if t.get("status") == "skipped"]

    if checks_failed > 0 or failed_tests:
        verdict = "FAIL"
    elif not tests or pending or skipped_tests:
        verdict = "INCOMPLETE"
    else:
        verdict = "PASS"

    screenshots = [rel(p) for p in sorted(SCREENSHOTS_DIR.glob("*.png"))]
    failed_checks = [
        {"test": t["id"], "name": c["name"], "detail": c.get("detail", "")}
        for t in tests for c in t.get("checks", []) if not c.get("ok")
    ]

    report = {
        "report": "IOSRecorder Phase 4 Device Test Report",
        "phase": 4,
        "generated_at": now_iso(),
        "verdict": verdict,
        "device": device,
        "plugin": plugin_info,
        "summary": {
            "tests_total": len(tests),
            "tests_passed": len(passed_tests),
            "tests_failed": len(failed_tests),
            "tests_skipped": len(skipped_tests),
            "checks_total": checks_total,
            "checks_passed": checks_passed,
            "checks_failed": checks_failed,
            "pending_tests": pending,
        },
        "tests": tests,
        "failed_checks": failed_checks,
        "screenshots_dir": rel(SCREENSHOTS_DIR),
        "screenshots": screenshots,
        "logs_dir": rel(LOGS_DIR),
    }

    (REPORTS / "test-report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    lines = []
    lines.append("IOSRecorder Phase 4 Device Test Report")
    lines.append("Generated: %s" % report["generated_at"])
    lines.append("Verdict: %s" % verdict)
    lines.append("")
    lines.append("Device: %s | iOS %s (%s) | arch %s | %s | udid %s" % (
        device["model"], device["ios_version"], device["ios_build"], device["arch"], device["jailbreak"], device["udid"]))
    lines.append("Plugin: %s %s | build commit %s | build run %s | test apps %s %s" % (
        PKG, version, build.get("commit", "unknown"), build.get("run_id", "unknown"),
        TESTAPPS_PKG, build.get("test_apps_version", "unknown")))
    lines.append("")
    lines.append("Tests: %d total, %d passed, %d failed, %d skipped | Checks: %d/%d passed" % (
        len(tests), len(passed_tests), len(failed_tests), len(skipped_tests), checks_passed, checks_total))
    if pending:
        lines.append("Pending tests: " + ", ".join(pending))
    lines.append("")
    for test in tests:
        lines.append("[%s] %s - %s (%d/%d checks)" % (
            test.get("status", "?").upper(), test.get("id"), test.get("name", ""),
            test.get("checks_passed", 0), test.get("checks_total", 0)))
        for check in test.get("checks", []):
            if not check.get("ok"):
                lines.append("    FAIL: %s :: %s" % (check.get("name"), check.get("detail", "")))
        for log_path in test.get("logs", []):
            lines.append("    log: " + log_path)
    lines.append("")
    lines.append("Screenshots: %s (%d files)%s" % (
        rel(SCREENSHOTS_DIR), len(screenshots),
        "" if screenshots else " - see UNAVAILABLE.txt"))
    lines.append("Logs: " + rel(LOGS_DIR))
    (REPORTS / "test-report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    return report


def record_result(test_id, checks, logs=None, screenshots=None, notes=None, started_at=None,
                  status=None, extra=None):
    """Writes reports/parts/<test_id>.json and rebuilds the aggregated report.

    `checks` is a Checks instance or a list of dicts / (name, ok, detail).
    Returns the number of failed checks.
    """
    if isinstance(checks, Checks):
        items = checks.items
    else:
        items = []
        for item in checks:
            if isinstance(item, dict):
                items.append({"name": str(item.get("name", "")), "ok": bool(item.get("ok")),
                              "detail": str(item.get("detail", ""))})
            else:
                name, ok = item[0], item[1]
                detail = item[2] if len(item) > 2 else ""
                items.append({"name": str(name), "ok": bool(ok), "detail": str(detail)})

    passed = sum(1 for c in items if c["ok"])
    failed = len(items) - passed
    if status is None:
        status = "passed" if (failed == 0 and items) else "failed"
    part = {
        "id": test_id,
        "name": TEST_TITLES.get(test_id, test_id),
        "status": status,
        "started_at": started_at or now_iso(),
        "finished_at": now_iso(),
        "checks_total": len(items),
        "checks_passed": passed,
        "checks_failed": failed,
        "checks": items,
        "failure_reasons": [
            c["name"] + (": " + c["detail"] if c["detail"] else "")
            for c in items if not c["ok"]
        ],
        "logs": [str(p) for p in (logs or [])],
        "screenshots": [str(p) for p in (screenshots or [])],
        "notes": list(notes or []),
        "extra": extra or {},
    }
    PARTS_DIR.mkdir(parents=True, exist_ok=True)
    (PARTS_DIR / (test_id + ".json")).write_text(json.dumps(part, indent=2, ensure_ascii=False), encoding="utf-8")
    # A finished/aborted test no longer needs a control lease held in the background.
    stop_lease_keeper()
    report = rebuild_report()
    print("REPORT: verdict=%s tests_passed=%d/%d checks_passed=%d/%d" % (
        report["verdict"], report["summary"]["tests_passed"], report["summary"]["tests_total"],
        report["summary"]["checks_passed"], report["summary"]["checks_total"]))
    return failed


def record_error(test_id, message, started_at=None):
    """Records a failed part when a test crashes before producing checks."""
    checks = [{"name": "test execution", "ok": False, "detail": message}]
    return record_result(test_id, checks, started_at=started_at)
