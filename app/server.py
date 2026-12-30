#!/usr/bin/env python3
"""IOSRecorder local web console backend.

Serves a single-page control panel on http://127.0.0.1:8766 and proxies the
device HTTP service (127.0.0.1:18080 over an iproxy USB tunnel).

Run:
    python app/server.py [--port 8766] [--no-browser]
"""
import argparse
import atexit
import datetime
import json
import logging
import os
import re
import shutil
import socket
import string
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from pathlib import Path

import requests
from flask import Flask, abort, jsonify, request, send_file, send_from_directory

FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent)) if FROZEN else Path(__file__).resolve().parent
EXEC_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent.parent
ROOT = BUNDLE_DIR if FROZEN else Path(__file__).resolve().parent.parent
APP_DIR = (BUNDLE_DIR / "app") if FROZEN else Path(__file__).resolve().parent
STATIC_DIR = (BUNDLE_DIR / "static") if FROZEN else (APP_DIR / "static")
EXPORTS_DIR = (EXEC_DIR / "exports") if FROZEN else (ROOT / "exports")
def locate_tools_dir():
    """Best-effort lookup of the libimobiledevice tools (iproxy/idevice_id/...)."""
    local_tools = EXEC_DIR / "tools" / "iproxy"
    if (local_tools / ("iproxy.exe" if os.name == "nt" else "iproxy")).exists():
        return local_tools
    env_tools = os.environ.get("IOSRECORDER_TOOLS")
    if env_tools and (Path(env_tools) / "iproxy").exists():
        return Path(env_tools) / "iproxy"
    on_path = shutil.which("iproxy")
    if on_path:
        return Path(on_path).parent
    for letter in string.ascii_uppercase:
        cand = Path("%s:/tools/iproxy" % letter)
        if cand.exists():
            return cand
    return local_tools


TOOLS_DIR = locate_tools_dir()

sys.path.insert(0, str(ROOT / "scripts"))
import validate_json  # noqa: E402
from control_lease import ControlLease  # noqa: E402
import convert_to_ascript  # noqa: E402

if FROZEN and (ROOT / "schemas" / "recording.schema.json").exists():
    validate_json.SCHEMA_PATH = ROOT / "schemas" / "recording.schema.json"

DEVICE_HTTP = "http://127.0.0.1:18080"
HTTP_TUNNEL_PORT = 18080
HTTP_TUNNEL_REMOTE = 18080
SSH_TUNNEL_PORT = 2222
CONTROL_TUNNEL_PORT = 18082
CONTROL_TUNNEL_REMOTE = 18082
DEFAULT_UI_PORT = 8766
ALLOWED_EVENTS = ("click", "swipe", "long_press")
MAX_PAUSE_THRESHOLD = 3600.0
LIVE_MAX_ACTIONS = 5000

# Built-in target resolutions for pixel-coordinate export.
RESOLUTION_PRESETS = {
    "iphone-x": {
        "id": "iphone-x", "label": "iPhone X",
        "pixels_width": 1125, "pixels_height": 2436,
        "points_width": 375, "points_height": 812, "scale": 3,
    },
    "iphone-xr": {
        "id": "iphone-xr", "label": "iPhone XR",
        "pixels_width": 828, "pixels_height": 1792,
        "points_width": 414, "points_height": 896, "scale": 2,
    },
}
# ProductType -> built-in preset id (display / fallback for older tweak builds).
MODEL_RESOLUTION = {
    "iPhone10,3": "iphone-x",
    "iPhone10,6": "iphone-x",
    "iPhone11,8": "iphone-xr",
}

app = Flask(__name__, static_folder=None)
app.json.ensure_ascii = False
logging.getLogger("werkzeug").setLevel(logging.ERROR)

_tls = threading.local()
_lock = threading.RLock()
_logs = deque(maxlen=400)
_iproxy_procs = []  # [{"port", "proc", "udid", "started"}]

_usb_lock = threading.Lock()
_usb_cache = {"ts": 0.0, "udids": [], "refreshing": False}

_device_lock = threading.Lock()
_device_cache = {"udid": None, "ts": 0.0, "model": "", "ios": "", "refreshing": False}

_live_cache = {"key": None, "payload": None}
_control = None
_control_lock = threading.Lock()
_archive_lock = threading.Lock()
# Serializes export file writes: the archive watcher / stop-triggered auto
# archive and explicit /api/export calls can otherwise race on the same target
# path and fail with PermissionError on Windows (os.replace file in use).
_export_lock = threading.Lock()
_archive_watcher_started = False


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def rel(path):
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def log(level, message):
    entry = {
        "ts": datetime.datetime.now().strftime("%H:%M:%S"),
        "iso": now_iso(),
        "level": level,
        "msg": str(message),
    }
    _logs.append(entry)
    print("[%s] %-5s %s" % (entry["ts"], level.upper(), entry["msg"]), flush=True)


def http_session():
    """One requests.Session per worker thread (Session is not thread-safe)."""
    session = getattr(_tls, "session", None)
    if session is None:
        session = requests.Session()
        session.trust_env = False
        _tls.session = session
    return session


def find_tool(name):
    for cand in (TOOLS_DIR / (name + ".exe"), TOOLS_DIR / name):
        if cand.exists():
            return str(cand)
    return shutil.which(name)


def tcp_open(port, host="127.0.0.1", timeout=1.2):
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((host, int(port)))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def tcp_probe(port, timeout=1.2, attempts=2):
    """Probe a port, retrying once so a busy tunnel is not reported as closed."""
    for attempt in range(attempts):
        if tcp_open(port, timeout=timeout):
            return True
        if attempt + 1 < attempts:
            time.sleep(0.08)
    return False


def create_no_window_flag():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _query_udids():
    tool = find_tool("idevice_id")
    if not tool:
        return []
    try:
        proc = subprocess.run([tool, "-l"], capture_output=True, text=True, timeout=6)
    except Exception:  # noqa: BLE001
        return []
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _refresh_udids():
    fresh = _query_udids()
    with _usb_lock:
        now = time.time()
        if not fresh and _usb_cache["udids"] and now - _usb_cache["ts"] < 15.0:
            # usbmuxd occasionally returns an empty list for a moment; keep the
            # last known device instead of flapping the UI.
            fresh = list(_usb_cache["udids"])
        _usb_cache["udids"] = fresh
        _usb_cache["ts"] = time.time()
        _usb_cache["refreshing"] = False


def list_udids(max_age=2.0):
    """Non-blocking cached `idevice_id -l`: refresh happens in a background
    thread so a slow usbmuxd answer never stalls /api/status."""
    now = time.time()
    with _usb_lock:
        if now - _usb_cache["ts"] >= max_age and not _usb_cache["refreshing"]:
            _usb_cache["refreshing"] = True
            threading.Thread(target=_refresh_udids, daemon=True, name="usb-refresh").start()
        return list(_usb_cache["udids"])


def list_udids_sync():
    """Synchronous device list for explicit user actions (connect)."""
    _refresh_udids()
    with _usb_lock:
        return list(_usb_cache["udids"])


def _refresh_device_details(udid):
    model = ""
    ios = ""
    tool = find_tool("ideviceinfo")
    if tool and udid:
        for key in ("ProductType", "ProductVersion"):
            try:
                proc = subprocess.run([tool, "-u", udid, "-k", key],
                                      capture_output=True, text=True, timeout=5)
                value = proc.stdout.strip() if proc.returncode == 0 else ""
            except Exception:  # noqa: BLE001
                value = ""
            if key == "ProductType":
                model = value
            else:
                ios = value
    with _device_lock:
        if _device_cache["udid"] == udid:
            _device_cache["model"] = model or _device_cache["model"]
            _device_cache["ios"] = ios or _device_cache["ios"]
            _device_cache["ts"] = time.time()
        _device_cache["refreshing"] = False


def device_details(udid):
    """Return cached (model, ios) immediately; refresh in a background thread."""
    now = time.time()
    with _device_lock:
        if _device_cache["udid"] != udid:
            _device_cache.update({"udid": udid, "ts": 0.0, "model": "", "ios": "", "refreshing": False})
        if now - _device_cache["ts"] >= 60.0 and not _device_cache["refreshing"]:
            _device_cache["refreshing"] = True
            threading.Thread(target=_refresh_device_details, args=(udid,), daemon=True,
                             name="device-details").start()
        return _device_cache["model"], _device_cache["ios"]


def prune_procs_locked():
    _iproxy_procs[:] = [item for item in _iproxy_procs if item["proc"].poll() is None]


def tunnel_status(port, assume_open=False, timeout=1.2, attempts=2):
    with _lock:
        prune_procs_locked()
        owned = any(item["port"] == port for item in _iproxy_procs)
    is_open = True if assume_open else tcp_probe(port, timeout=timeout, attempts=attempts)
    return {
        "port": port,
        "open": is_open,
        "owned": owned and is_open,
        "external": is_open and not owned,
    }


def ensure_tunnel(port, remote_port, udid=""):
    with _lock:
        prune_procs_locked()
        if tcp_open(port):
            owned = any(item["port"] == port for item in _iproxy_procs)
            log("info", "端口 %d 已可转发（%s），直接复用" % (port, "控制台启动" if owned else "外部 iproxy"))
            return True
        tool = find_tool("iproxy")
        if not tool:
            log("error", "未找到 iproxy 可执行文件（设置 IOSRECORDER_TOOLS 或加入 PATH）")
            return False
        cmd = [tool]
        if udid:
            cmd += ["-u", udid]
        cmd += [str(port), str(remote_port)]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=create_no_window_flag())
        except Exception as exc:  # noqa: BLE001
            log("error", "启动 iproxy 失败: %s" % exc)
            return False
        _iproxy_procs.append({"port": port, "proc": proc, "udid": udid, "started": time.time()})
        log("info", "启动 iproxy（pid %d）: 本机 %d -> 设备 %d" % (proc.pid, port, remote_port))
        deadline = time.time() + 4.0
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            if tcp_open(port):
                return True
            time.sleep(0.1)
        log("error", "iproxy 端口 %d 未就绪" % port)
        return False


def shutdown_tunnels():
    with _lock:
        for item in _iproxy_procs:
            if item["proc"].poll() is None:
                try:
                    item["proc"].terminate()
                except Exception:  # noqa: BLE001
                    pass
        _iproxy_procs.clear()


atexit.register(shutdown_tunnels)


def device_request(method, path, payload=None, timeout=4.0):
    try:
        resp = http_session().request(method, DEVICE_HTTP + path, json=payload, timeout=timeout)
    except requests.RequestException as exc:
        return None, None, "无法连接设备服务（127.0.0.1:18080）: %s" % type(exc).__name__
    try:
        data = resp.json()
    except ValueError:
        data = None
    return resp.status_code, data, None


def device_error_message(data, code):
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        err = data["error"]
        if err.get("message"):
            return str(err.get("message"))
    return "设备服务返回状态 %s" % code


def device_error_code(data):
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        return str(data["error"].get("code") or "")
    return ""


def normalize_screen(value):
    """Return a clean {points_*, pixels_*, scale} dict, or None when invalid."""
    if not isinstance(value, dict):
        return None
    out = {}
    for key in ("points_width", "points_height", "pixels_width", "pixels_height", "scale"):
        v = value.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
            return None
        out[key] = float(v) if isinstance(v, float) else v
    return out


def describe_resolution(screen):
    if not isinstance(screen, dict):
        return ""
    text = "%g×%g px" % (screen.get("pixels_width", 0), screen.get("pixels_height", 0))
    if screen.get("scale"):
        text += " @%gx" % screen["scale"]
    return text


def preset_screen(preset_id, source="preset"):
    preset = RESOLUTION_PRESETS.get(preset_id)
    if not preset:
        return None
    info = dict(preset)
    info["source"] = source
    return info


def collect_status():
    udids = list_udids()
    result = {
        "time": now_iso(),
        "usb": {"count": len(udids), "udids": udids, "target": udids[0] if udids else ""},
        "device": {"model": "", "ios": "", "screen": None, "resolution": ""},
        "tunnels": {"http": {"port": HTTP_TUNNEL_PORT, "open": False, "owned": False, "external": False},
                    "ssh": {"port": SSH_TUNNEL_PORT, "open": False, "owned": False, "external": False}},
        "health": None,
        "connected": False,
        "recording": False,
        "session_id": None,
        "action_count": 0,
        "pause_threshold": None,
        "events": [],
        "stop_reason": None,
        "discarded": False,
        "idle_timeout_s": None,
        "max_duration_s": None,
        "max_actions": None,
        "idle_remaining_s": None,
        "active_touches": 0,
        "control": {"port": CONTROL_TUNNEL_PORT, "connected": False, "client_id": None, "error": ""},
        "error": "",
    }
    model = ""
    if udids:
        model, ios = device_details(udids[0])
        result["device"].update({"model": model, "ios": ios, "udid": udids[0]})

    # Talk to the device first: probing the tunnel port on every poll produced
    # half-open connections (HTTP 400 on the device) and could stall the single
    # threaded device server, which looked like "connected / disconnected" flapping.
    code, health, err = device_request("GET", "/health", timeout=3.5)
    if err or code != 200 or not isinstance(health, dict):
        # A single slow/failed probe must not flip the UI to "disconnected".
        time.sleep(0.15)
        code, health, err = device_request("GET", "/health", timeout=3.5)
    if err or code != 200 or not isinstance(health, dict):
        http_tunnel = tunnel_status(HTTP_TUNNEL_PORT)
        result["tunnels"]["http"] = http_tunnel
        result["tunnels"]["ssh"] = tunnel_status(SSH_TUNNEL_PORT, timeout=0.4, attempts=1)
        if not http_tunnel["open"]:
            result["error"] = "HTTP 转发隧道（18080）未建立，请点击“连接手机”"
        else:
            result["error"] = err or device_error_message(health, code)
        return result

    # Device answered: the HTTP tunnel is open by definition; avoid extra probes.
    result["tunnels"]["http"] = tunnel_status(HTTP_TUNNEL_PORT, assume_open=True)
    result["tunnels"]["ssh"] = tunnel_status(SSH_TUNNEL_PORT, timeout=0.4, attempts=1)
    result["tunnels"]["control"] = tunnel_status(CONTROL_TUNNEL_PORT, timeout=0.3, attempts=1)
    try:
        ctrl = get_control()
        result["control"] = {"port": CONTROL_TUNNEL_PORT, "connected": bool(ctrl.connected),
                             "client_id": ctrl.client_id, "error": ctrl.last_error}
    except Exception:  # noqa: BLE001
        pass
    result["health"] = health
    result["connected"] = True
    screen = normalize_screen(health.get("screen"))
    if screen:
        result["device"]["screen"] = screen
        result["device"]["resolution"] = describe_resolution(screen)
    else:
        fallback = preset_screen(MODEL_RESOLUTION.get(model, ""))
        if fallback:
            result["device"]["screen"] = {k: fallback[k] for k in
                                          ("points_width", "points_height", "pixels_width", "pixels_height", "scale")}
            result["device"]["resolution"] = describe_resolution(fallback) + "（内置）"
    if not result["device"]["ios"]:
        result["device"]["ios"] = str(health.get("system_version", ""))

    code, status, err = device_request("GET", "/record/status", timeout=3.0)
    if code == 200 and isinstance(status, dict):
        result["recording"] = bool(status.get("recording"))
        result["session_id"] = status.get("session_id")
        result["action_count"] = int(status.get("action_count") or 0)
        result["pause_threshold"] = status.get("pause_threshold")
        result["events"] = status.get("events") or []
        result["stop_reason"] = status.get("stop_reason")
        result["discarded"] = bool(status.get("discarded"))
        result["idle_timeout_s"] = status.get("idle_timeout_s")
        result["max_duration_s"] = status.get("max_duration_s")
        result["max_actions"] = status.get("max_actions")
        result["idle_remaining_s"] = status.get("idle_remaining_s")
        result["active_touches"] = status.get("active_touches") or 0
    elif isinstance(health, dict):
        result["recording"] = bool(health.get("recording"))
        sid = health.get("session_id")
        if isinstance(sid, str):
            result["session_id"] = sid
    return result


def _trim_live(payload, limit):
    actions = payload["actions"]
    trimmed = actions[-limit:] if limit < len(actions) else actions
    merged = dict(payload)
    merged["actions"] = trimmed
    merged["offset"] = payload["offset"] + (len(actions) - len(trimmed))
    return merged


def collect_live(limit=2000):
    """Live snapshot: cheap /record/status first; only export when the session
    or its action count actually changed (export is expensive on the device)."""
    code, status, err = device_request("GET", "/record/status", timeout=3.0)
    if err:
        return None, err, 502
    if code != 200 or not isinstance(status, dict):
        return None, device_error_message(status, code), code
    key = (status.get("session_id"), int(status.get("action_count") or 0))
    with _lock:
        cached = _live_cache["payload"] if _live_cache["key"] == key else None
    if cached is not None:
        return _trim_live(cached, limit), None, 200

    code, doc, err = device_request("GET", "/record/export", timeout=10.0)
    if err:
        return None, err, 502
    if code != 200 or not isinstance(doc, dict):
        return None, device_error_message(doc, code), code
    actions = doc.get("actions") if isinstance(doc.get("actions"), list) else []
    counts = {"click": 0, "swipe": 0, "long_press": 0, "pause": 0}
    bundles = {}
    for action in actions:
        action_type = action.get("type", "unknown")
        counts[action_type] = counts.get(action_type, 0) + 1
        bundle = str(action.get("bundle_id", "unknown"))
        bundles[bundle] = bundles.get(bundle, 0) + 1
    keep = actions[-LIVE_MAX_ACTIONS:]
    payload = {
        "session_id": doc.get("session_id"),
        "total": len(actions),
        "counts": counts,
        "bundles": bundles,
        "actions": keep,
        "offset": len(actions) - len(keep),
    }
    with _lock:
        _live_cache.update({"key": key, "payload": payload})
    return _trim_live(payload, limit), None, 200


def summarize_actions(actions):
    counts = {"click": 0, "swipe": 0, "long_press": 0, "pause": 0}
    bundles = {}
    timestamps = []
    for action in actions:
        if not isinstance(action, dict):
            continue
        action_type = action.get("type", "unknown")
        counts[action_type] = counts.get(action_type, 0) + 1
        bundle = str(action.get("bundle_id", "unknown"))
        bundles[bundle] = bundles.get(bundle, 0) + 1
        try:
            timestamps.append(float(action.get("timestamp", 0.0)))
        except (TypeError, ValueError):
            pass
    return {
        "total": len(actions),
        "counts": counts,
        "bundles": bundles,
        "first_timestamp": min(timestamps) if timestamps else None,
        "last_timestamp": max(timestamps) if timestamps else None,
    }


def safe_session_slug(session_id):
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(session_id or "session"))[:80]


def _px_point(point, pw, ph):
    return {"x": round(float(point["x"]) * pw, 1), "y": round(float(point["y"]) * ph, 1)}


def add_pixel_fields(actions, target_screen):
    """Return copies of actions with pixel coordinates for the target screen."""
    pw = float(target_screen["pixels_width"])
    ph = float(target_screen["pixels_height"])
    annotated = []
    for action in actions:
        if not isinstance(action, dict):
            continue
        item = dict(action)
        action_type = item.get("type")
        try:
            if action_type in ("click", "long_press") and "x" in item and "y" in item:
                item["x_px"] = round(float(item["x"]) * pw, 1)
                item["y_px"] = round(float(item["y"]) * ph, 1)
            elif action_type == "swipe":
                if isinstance(item.get("start"), dict) and isinstance(item.get("end"), dict):
                    item["start_px"] = _px_point(item["start"], pw, ph)
                    item["end_px"] = _px_point(item["end"], pw, ph)
                if isinstance(item.get("path"), list):
                    item["path_px"] = [_px_point(p, pw, ph) for p in item["path"] if isinstance(p, dict)]
        except (KeyError, TypeError, ValueError):
            pass
        annotated.append(item)
    return annotated


def resolve_target_screen(target, capture_screen, model):
    """Pick the pixel target: built-in preset, or the connected device screen."""
    if target in RESOLUTION_PRESETS:
        return preset_screen(target)
    preset_id = MODEL_RESOLUTION.get(model or "")
    if capture_screen:
        return {
            "id": "device-%dx%d" % (int(capture_screen["pixels_width"]), int(capture_screen["pixels_height"])),
            "label": "当前连接手机",
            "pixels_width": capture_screen["pixels_width"],
            "pixels_height": capture_screen["pixels_height"],
            "points_width": capture_screen["points_width"],
            "points_height": capture_screen["points_height"],
            "scale": capture_screen["scale"],
            "source": "device",
        }
    if preset_id:
        return preset_screen(preset_id)
    return None


def do_export(target="auto"):
    code, doc, err = device_request("GET", "/record/export", timeout=15.0)
    if err:
        return None, 502, err
    if code != 200 or not isinstance(doc, dict):
        status = 404 if code == 404 else 502
        return None, status, device_error_message(doc, code)
    actions = doc.get("actions") if isinstance(doc.get("actions"), list) else []
    capture_screen = normalize_screen(doc.get("screen"))

    model = ""
    udids = list_udids()
    if udids:
        model, _ = device_details(udids[0])
    target_screen = resolve_target_screen(target, capture_screen, model)
    if target_screen is None:
        return None, 400, "无法确定目标分辨率：请在控制台选择 iPhone X / iPhone XR"

    document = dict(doc)
    if capture_screen:
        document["screen"] = capture_screen
    document["target_screen"] = {k: v for k, v in target_screen.items() if v is not None}
    document["actions"] = add_pixel_fields(actions, target_screen)

    schema_errors = validate_json.validate_document(document)
    out_actions = document["actions"]
    summary = summarize_actions(out_actions)
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    session_slug = safe_session_slug(doc.get("session_id"))
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    target_slug = safe_session_slug(target_screen["id"])
    base_name = "IOSRecorder_%s_%s_%s" % (session_slug, stamp, target_slug)
    payload = json.dumps(document, indent=2, ensure_ascii=False)
    with _export_lock:
        target_path = EXPORTS_DIR / (base_name + ".json")
        if target_path.exists():
            index = 2
            while (EXPORTS_DIR / ("%s-%d.json" % (base_name, index))).exists():
                index += 1
            target_path = EXPORTS_DIR / ("%s-%d.json" % (base_name, index))
        tmp = target_path.with_name(target_path.name + ".%d.tmp" % threading.get_ident())
        try:
            tmp.write_text(payload, encoding="utf-8")
            tmp.replace(target_path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
    log("info", "导出成功：%s（%d 条事件，目标 %s %s，schema 校验%s）" % (
        target_path.name, len(out_actions), target_screen["label"],
        describe_resolution(target_screen), "通过" if not schema_errors else "失败"))
    return {
        "file": target_path.name,
        "path": rel(target_path),
        "size": target_path.stat().st_size,
        "session_id": doc.get("session_id"),
        "schema_valid": not schema_errors,
        "schema_errors": schema_errors[:5],
        "summary": summary,
        "target_screen": document["target_screen"],
        "capture_screen": capture_screen,
        "download_url": "/api/exports/%s?download=1" % target_path.name,
        "view_url": "/api/exports/%s" % target_path.name,
    }, 200, ""


def do_ascript_export(target="auto", click_ms=80, move_step_ms=30, min_sleep_ms=0, standalone=False):
    """Convert the device's current session into an ascript mouse_actions .py file."""
    code, doc, err = device_request("GET", "/record/export", timeout=15.0)
    if err:
        return None, 502, err
    if code != 200 or not isinstance(doc, dict):
        status = 404 if code == 404 else 502
        return None, status, device_error_message(doc, code)
    capture_screen = normalize_screen(doc.get("screen"))
    model = ""
    udids = list_udids()
    if udids:
        model, _ = device_details(udids[0])
    target_screen = resolve_target_screen(target, capture_screen, model)
    if target_screen is None:
        return None, 400, "无法确定目标分辨率：请在控制台选择 iPhone X / iPhone XR"
    try:
        converted = convert_to_ascript.convert_document(
            doc,
            screen=(int(target_screen["pixels_width"]), int(target_screen["pixels_height"])),
            click_ms=click_ms, move_step_ms=move_step_ms, min_sleep_ms=min_sleep_ms)
    except ValueError as exc:
        return None, 400, "转换失败：%s" % exc
    script = convert_to_ascript.format_python(
        converted, doc=doc, source_name="IOSRecorder console export", standalone=standalone)

    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    session_slug = safe_session_slug(doc.get("session_id"))
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    target_slug = safe_session_slug(target_screen["id"])
    base_name = "IOSRecorder_%s_%s_%s_ascript" % (session_slug, stamp, target_slug)
    with _export_lock:
        target_path = EXPORTS_DIR / (base_name + ".py")
        if target_path.exists():
            index = 2
            while (EXPORTS_DIR / ("%s-%d.py" % (base_name, index))).exists():
                index += 1
            target_path = EXPORTS_DIR / ("%s-%d.py" % (base_name, index))
        tmp = target_path.with_name(target_path.name + ".%d.tmp" % threading.get_ident())
        try:
            tmp.write_text(script, encoding="utf-8", newline="\n")
            tmp.replace(target_path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
    stats = converted["stats"]
    log("info", "AScript 导出成功：%s（%d 命令：click=%d long_press=%d swipe=%d move=%d sleep=%d，目标 %s %s）" % (
        target_path.name, stats["commands"], stats["clicks"], stats["long_presses"], stats["swipes"],
        stats["moves"], stats["sleeps"], target_screen["label"], describe_resolution(target_screen)))
    return {
        "file": target_path.name,
        "path": rel(target_path),
        "size": target_path.stat().st_size,
        "session_id": doc.get("session_id"),
        "screen": stats["screen"],
        "target_screen": target_screen,
        "stats": stats,
        "preview": converted["commands"][:20],
        "download_url": "/api/exports/%s?download=1" % target_path.name,
        "view_url": "/api/exports/%s" % target_path.name,
    }, 200, ""


def list_exports(limit=60):
    if not EXPORTS_DIR.exists():
        return []
    files = sorted(
        list(EXPORTS_DIR.glob("*.json")) + list(EXPORTS_DIR.glob("*.py")),
        key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    items = []
    for path in files:
        item = {
            "file": path.name,
            "size": path.stat().st_size,
            "modified": datetime.datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds"),
            "download_url": "/api/exports/%s?download=1" % path.name,
            "view_url": "/api/exports/%s" % path.name,
        }
        if path.suffix.lower() == ".py":
            item["kind"] = "ascript"
            items.append(item)
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            actions = doc.get("actions") if isinstance(doc.get("actions"), list) else []
            item["session_id"] = doc.get("session_id")
            item["summary"] = summarize_actions(actions)
            target = doc.get("target_screen")
            if isinstance(target, dict):
                item["target_label"] = target.get("label")
                item["target_resolution"] = "%g×%g" % (target.get("pixels_width", 0), target.get("pixels_height", 0))
        except Exception:  # noqa: BLE001
            item["error"] = "无法解析 JSON"
        items.append(item)
    return items


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------

@app.get("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.get("/favicon.ico")
def favicon():
    return "", 204


def get_control():
    global _control
    with _control_lock:
        if _control is None:
            def on_state(connected, error):
                if connected:
                    log("info", "控制通道已连接（%s）" % _control.client_id)
                else:
                    log("warn", "控制通道断开：%s" % (error or "unknown"))
            def on_event(msg):
                if not isinstance(msg, dict):
                    return
                event = msg.get("event")
                if event == "discarded":
                    log("warn", "设备录制已丢弃（%s）" % (msg.get("reason") or ""))
                elif event == "state":
                    st = msg.get("status") if isinstance(msg.get("status"), dict) else {}
                    if st.get("recording") is False and st.get("session_id"):
                        threading.Thread(target=auto_archive_pending, args=("event",), daemon=True).start()
            _control = ControlLease(on_event=on_event, on_state_change=on_state)
            _control.start()
        return _control


def archived_session_file(session_id):
    if not session_id or not EXPORTS_DIR.exists():
        return None
    slug = safe_session_slug(session_id)
    for path in EXPORTS_DIR.glob("*%s*.json" % slug):
        return path
    return None


def auto_archive_pending(reason="poll"):
    if not _archive_lock.acquire(False):
        return None
    try:
        if not tcp_open(HTTP_TUNNEL_PORT, timeout=0.4):
            return None
        code, status, _ = device_request("GET", "/record/status", timeout=2.5)
        if code != 200 or not isinstance(status, dict) or status.get("recording"):
            return None
        session_id = status.get("session_id")
        count = int(status.get("action_count") or 0)
        if not session_id or count <= 0 or archived_session_file(session_id):
            return None
        result, code2, err2 = do_export("auto")
        if result:
            stop_reason = str(status.get("stop_reason") or "")
            label = {"idle_timeout": "空闲自动停止", "max_duration": "最长录制自动停止",
                     "max_actions": "达到最大动作数自动停止"}.get(stop_reason, "录制已停止")
            log("info", "自动归档（%s）：%s → %s（schema %s）" % (
                label, session_id, result["file"], "通过" if result["schema_valid"] else "失败"))
            return result
        log("warn", "自动归档失败 session=%s: %s" % (session_id, err2 or code2))
        return None
    except Exception as exc:  # noqa: BLE001
        log("warn", "自动归档异常：%s" % exc)
        return None
    finally:
        _archive_lock.release()


def ensure_archive_watcher():
    global _archive_watcher_started
    if _archive_watcher_started:
        return
    _archive_watcher_started = True

    def loop():
        while True:
            time.sleep(1.0)
            try:
                auto_archive_pending("poll")
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=loop, name="archive-watcher", daemon=True).start()


@app.get("/api/status")
def api_status():
    return jsonify(collect_status())


@app.post("/api/connect")
def api_connect():
    body = request.get_json(silent=True) or {}
    udids = list_udids_sync()
    if not udids:
        log("warn", "连接失败：未检测到 USB 设备")
        return jsonify({"ok": False, "error": "未检测到 USB 设备，请检查数据线、解锁手机并信任此电脑", "status": collect_status()}), 400
    target = body.get("udid") if body.get("udid") in udids else udids[0]
    if not ensure_tunnel(HTTP_TUNNEL_PORT, HTTP_TUNNEL_REMOTE, target):
        return jsonify({"ok": False, "error": "iproxy 端口 18080 未就绪", "status": collect_status()}), 502
    if not ensure_tunnel(CONTROL_TUNNEL_PORT, CONTROL_TUNNEL_REMOTE, target):
        return jsonify({"ok": False, "error": "iproxy 端口 18082（控制通道）未就绪", "status": collect_status()}), 502
    ctrl = get_control()
    ensure_archive_watcher()
    deadline = time.time() + 3.5
    while time.time() < deadline and not ctrl.connected:
        time.sleep(0.1)
    time.sleep(0.2)
    status = collect_status()
    if not ctrl.connected:
        return jsonify({"ok": False, "error": "控制通道未连接（18082）：%s" % (ctrl.last_error or "tweak 未加载或正在 respring"),
                        "status": status}), 502
    if not status["connected"]:
        return jsonify({"ok": False, "error": "设备服务不可用（tweak 未加载 / 正在 respring / 版本不符）: %s" % status["error"], "status": status}), 502
    health = status.get("health") or {}
    log("info", "已连接设备 %s（iOS %s，插件 %s）" % (
        str(status["usb"]["target"])[:8],
        status["device"].get("ios") or health.get("system_version", "?"),
        health.get("version", "?")))
    return jsonify({"ok": True, "status": status})


@app.post("/api/disconnect")
def api_disconnect():
    stopped = []
    ctrl = _control
    if ctrl is not None:
        try:
            ctrl.stop()
        except Exception:  # noqa: BLE001
            pass
    with _lock:
        prune_procs_locked()
        for item in _iproxy_procs:
            if item["proc"].poll() is None:
                try:
                    item["proc"].terminate()
                except Exception:  # noqa: BLE001
                    pass
                stopped.append(item["port"])
        _iproxy_procs.clear()
    if stopped:
        log("info", "断开连接：已停止控制台启动的 iproxy 端口 %s" % ", ".join(str(p) for p in stopped))
    else:
        log("info", "断开连接：没有由控制台启动的 iproxy（外部隧道保持不动）")
    return jsonify({"ok": True, "stopped": stopped, "status": collect_status()})


@app.post("/api/record/start")
def api_record_start():
    body = request.get_json(silent=True) or {}
    events = body.get("events")
    if not isinstance(events, list) or not events or any(e not in ALLOWED_EVENTS for e in events):
        return jsonify({"ok": False, "error": "events 必须为 click / swipe / long_press 的非空子集"}), 400
    deduped = [e for e in ALLOWED_EVENTS if e in events]

    ctrl = get_control()
    if not ctrl.connected:
        return jsonify({"ok": False, "error": "控制台与设备控制通道未连接，不能在未连接状态下开始录制"}), 409

    def num_param(name, default, low, high):
        if name not in body or body.get(name) is None:
            return default, None
        value = body.get(name)
        if isinstance(value, bool):
            return None, "%s 必须是数字" % name
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None, "%s 必须是数字" % name
        if number != number or number < low or number > high:
            if not (low == 0 and number == 0):
                return None, "%s 必须在 %g–%g 之间（0 表示关闭）" % (name, low, high)
        if number > 0 and number < 1:
            return None, "%s 必须为 0 或 ≥1" % name
        return number, None

    pause = body.get("pause_threshold", 0)
    if isinstance(pause, bool):
        return jsonify({"ok": False, "error": "pause_threshold 必须为 0–3600 的数字（秒）"}), 400
    try:
        pause_value = float(pause if pause is not None else 0)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "pause_threshold 必须为 0–3600 的数字（秒）"}), 400
    if pause_value < 0 or pause_value > MAX_PAUSE_THRESHOLD:
        return jsonify({"ok": False, "error": "pause_threshold 必须为 0–3600 的数字（秒）"}), 400

    idle_timeout, err = num_param("idle_timeout_s", 30.0, 0, 3600)
    if err:
        return jsonify({"ok": False, "error": err}), 400
    max_duration, err = num_param("max_duration_s", 3600.0, 0, 86400)
    if err:
        return jsonify({"ok": False, "error": err}), 400
    max_actions_raw, err = num_param("max_actions", 50000.0, 0, 50000)
    if err:
        return jsonify({"ok": False, "error": err}), 400
    if max_actions_raw not in (0.0, round(max_actions_raw)):
        return jsonify({"ok": False, "error": "max_actions 必须为整数"}), 400
    if 0 < max_actions_raw < 100:
        return jsonify({"ok": False, "error": "max_actions 必须在 100–50000 之间（0 = 默认 50000）"}), 400
    max_actions = int(round(max_actions_raw)) if max_actions_raw else 50000

    code, prev, _ = device_request("GET", "/record/status", timeout=2.5)
    if code == 200 and isinstance(prev, dict) and not prev.get("recording"):
        prev_sid = prev.get("session_id")
        prev_count = int(prev.get("action_count") or 0)
        if prev_sid and prev_count > 0 and not archived_session_file(prev_sid):
            archived, acode, aerr = do_export("auto")
            if not archived:
                return jsonify({"ok": False, "error": "上一条会话尚未归档且自动导出失败（%s），已阻止开始新录制" % (aerr or acode)}), 409
            log("info", "开始新录制前已自动归档上一条会话 %s → %s" % (prev_sid, archived["file"]))

    payload = {
        "scope": "all", "events": deduped, "pause_threshold": pause_value,
        "idle_timeout_s": idle_timeout, "max_duration_s": max_duration,
        "max_actions": max_actions, "client_id": ctrl.client_id,
    }
    code, data, err = device_request("POST", "/record/start", payload)
    if err:
        log("error", "开始录制失败：%s" % err)
        return jsonify({"ok": False, "error": err}), 502
    if code != 200 or not isinstance(data, dict):
        message = device_error_message(data, code)
        log("warn", "开始录制被拒绝：%s" % message)
        return jsonify({"ok": False, "error": message, "device_status": code}), (409 if code == 409 else 400)
    threshold = data.get("pause_threshold")
    log("info", "开始录制：session=%s events=%s 停顿阈值=%gs 空闲停止=%gs 最长=%gs 最大动作=%s" % (
        data.get("session_id"), ",".join(deduped), threshold or 0, idle_timeout, max_duration, max_actions))
    return jsonify({"ok": True, "session_id": data.get("session_id"), "events": deduped,
                    "pause_threshold": threshold, "idle_timeout_s": data.get("idle_timeout_s"),
                    "max_duration_s": data.get("max_duration_s"), "max_actions": data.get("max_actions")})


@app.post("/api/record/stop")
def api_record_stop():
    code, data, err = device_request("POST", "/record/stop")
    if err:
        log("error", "停止录制失败：%s" % err)
        return jsonify({"ok": False, "error": err}), 502
    if code != 200 or not isinstance(data, dict):
        message = device_error_message(data, code)
        if (code == 409 and device_error_code(data) == "not_recording") or \
                code == 400 and message == "no active recording session":
            # Idempotent stop: the session already ended (idle auto-stop, sleep
            # discard, another tab, or a double click). Not an error.
            log("info", "停止录制：设备当前没有进行中的录制（已停止或已自动停止）")
            threading.Thread(target=auto_archive_pending, args=("stop",), daemon=True).start()
            return jsonify({"ok": True, "session_id": None, "action_count": 0,
                            "stop_reason": None, "already_stopped": True})
        log("warn", "停止录制被拒绝：%s" % message)
        return jsonify({"ok": False, "error": message, "device_status": code}), (409 if code == 409 else 400)
    log("info", "停止录制：session=%s action_count=%s" % (data.get("session_id"), data.get("action_count")))
    threading.Thread(target=auto_archive_pending, args=("stop",), daemon=True).start()
    return jsonify({"ok": True, "session_id": data.get("session_id"), "action_count": data.get("action_count"),
                    "stop_reason": data.get("stop_reason")})


@app.get("/api/record/live")
def api_record_live():
    try:
        limit = int(request.args.get("limit", "2000"))
    except ValueError:
        limit = 2000
    limit = max(50, min(limit, LIVE_MAX_ACTIONS))
    live, err, code = collect_live(limit)
    if live is None:
        return jsonify({"ok": False, "error": err or "无法获取实时事件"}), (404 if code == 404 else 502)
    return jsonify({"ok": True, **live})


@app.post("/api/export")
def api_export():
    body = request.get_json(silent=True) or {}
    target = body.get("target") or "auto"
    if target not in RESOLUTION_PRESETS and target not in ("auto", "device"):
        return jsonify({"ok": False, "error": "未知的导出分辨率 target=%s（可选 auto / iphone-x / iphone-xr）" % target}), 400
    try:
        result, code, err = do_export(target)
    except Exception as exc:  # noqa: BLE001
        log("error", "导出失败：%s: %s" % (type(exc).__name__, exc))
        return jsonify({"ok": False, "error": "导出失败：%s" % exc}), 500
    if result is None:
        return jsonify({"ok": False, "error": err}), code
    return jsonify({"ok": True, "export": result})


@app.post("/api/export/ascript")
def api_export_ascript():
    body = request.get_json(silent=True) or {}
    target = body.get("target") or "auto"
    if target not in RESOLUTION_PRESETS and target not in ("auto", "device"):
        return jsonify({"ok": False, "error": "未知的导出分辨率 target=%s（可选 auto / iphone-x / iphone-xr）" % target}), 400

    def int_param(name, default, low, high):
        value = body.get(name, default)
        if isinstance(value, bool):
            raise ValueError("%s 必须是 %d–%d 的整数" % (name, low, high))
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ValueError("%s 必须是 %d–%d 的整数" % (name, low, high))
        if number < low or number > high:
            raise ValueError("%s 必须是 %d–%d 的整数" % (name, low, high))
        return number

    try:
        click_ms = int_param("click_ms", 80, 10, 10000)
        # move_step_ms: target duration of each emitted move (default 30ms);
        # legacy clients may still send min_move_ms.
        if "move_step_ms" in body:
            move_step_ms = int_param("move_step_ms", 30, 5, 1000)
        elif "min_move_ms" in body:
            move_step_ms = int_param("min_move_ms", 30, 5, 1000)
        else:
            move_step_ms = 30
        min_sleep_ms = int_param("min_sleep_ms", 0, 0, 10000)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    try:
        result, code, err = do_ascript_export(target, click_ms=click_ms, move_step_ms=move_step_ms,
                                              min_sleep_ms=min_sleep_ms)
    except Exception as exc:  # noqa: BLE001
        log("error", "AScript 导出失败：%s: %s" % (type(exc).__name__, exc))
        return jsonify({"ok": False, "error": "AScript 导出失败：%s" % exc}), 500
    if result is None:
        return jsonify({"ok": False, "error": err}), code
    return jsonify({"ok": True, "export": result})


@app.get("/api/exports")
def api_exports():
    return jsonify({"ok": True, "exports": list_exports(), "dir": rel(EXPORTS_DIR)})


@app.get("/api/exports/<path:name>")
def api_export_file(name):
    safe_name = Path(name).name
    target = EXPORTS_DIR / safe_name
    suffix = target.suffix.lower()
    if suffix not in (".json", ".py") or not target.exists():
        abort(404)
    mimetype = "application/json" if suffix == ".json" else "text/x-python"
    return send_file(str(target), as_attachment=("download" in request.args),
                     download_name=safe_name, mimetype=mimetype)


@app.get("/api/logs")
def api_logs():
    return jsonify({"ok": True, "logs": list(_logs)})


# ---------------------------------------------------------------------------
# entrypoint
# ---------------------------------------------------------------------------

def startup_auto_connect(port):
    """Best-effort auto-connect on startup: open USB tunnels and wait for the lease.
    Never changes ports on collision; simply tries again until connected."""
    deadline = time.time() + 45.0
    while time.time() < deadline:
        try:
            session = http_session()
            resp = session.post("http://127.0.0.1:%d/api/connect" % port, json={}, timeout=15)
            data = resp.json()
            if resp.status_code == 200 and data.get("ok"):
                log("info", "启动自动连接成功（控制通道 %s）" % ("已连接" if (data.get("status") or {}).get("control", {}).get("connected") else "待重连"))
                return
        except Exception as exc:  # noqa: BLE001
            log("info", "启动自动连接重试中：%s" % str(exc)[:80])
        time.sleep(3.0)
    log("info", "启动自动连接未在超时内完成；可在页面手动点击「连接手机」")


def main():
    parser = argparse.ArgumentParser(description="IOSRecorder local web console")
    parser.add_argument("--port", type=int, default=int(os.environ.get("IOSRECORDER_UI_PORT", DEFAULT_UI_PORT)))
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    ensure_archive_watcher()
    get_control()
    log("info", "IOSRecorder 控制台已启动：http://127.0.0.1:%d/ （导出目录 %s）" % (args.port, rel(EXPORTS_DIR)))
    log("info", "工具路径：iproxy=%s idevice_id=%s ideviceinfo=%s" % (
        find_tool("iproxy") or "MISSING", find_tool("idevice_id") or "MISSING", find_tool("ideviceinfo") or "MISSING"))
    threading.Thread(target=startup_auto_connect, args=(args.port,), daemon=True, name="startup-auto-connect").start()
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open("http://127.0.0.1:%d/" % args.port)).start()
    try:
        app.run(host="127.0.0.1", port=args.port, threaded=True, use_reloader=False)
    finally:
        shutdown_tunnels()
    return 0


if __name__ == "__main__":
    sys.exit(main())
