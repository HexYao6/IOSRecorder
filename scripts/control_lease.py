#!/usr/bin/env python3
"""Persistent control-channel client for IOSRecorder (device port 18082).

The device only accepts /record/start while a control client is connected and
authorized (client_id). The console backend and the test helpers hold one
ControlLease for the lifetime of the process; it keeps the TCP connection alive
with ping/pong every ~1.2s and exposes push events from the device.
"""
import json
import socket
import threading
import time
import uuid

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18082
HELLO_LEASE_MS = 5000


class ControlLease:
    def __init__(self, host=DEFAULT_HOST, port=DEFAULT_PORT, client_id=None, on_event=None, on_state_change=None):
        self.host = host
        self.port = int(port)
        self.client_id = client_id or ("console-%s" % uuid.uuid4().hex[:16])
        self.on_event = on_event
        self.on_state_change = on_state_change
        self.connected = False
        self.lease_ms = HELLO_LEASE_MS
        self.last_error = ""
        self.last_event = None
        self._sock = None
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()

    def start(self):
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="iosrecorder-control", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._close()
        if self._thread:
            self._thread.join(timeout=2.0)
        self._set_connected(False)

    def _close(self):
        with self._lock:
            sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _set_connected(self, value, error=""):
        changed = (self.connected != value) or (error and error != self.last_error)
        self.connected = bool(value)
        if error:
            self.last_error = error
        if changed and self.on_state_change:
            try:
                self.on_state_change(self.connected, self.last_error)
            except Exception:
                pass

    def _send(self, obj):
        with self._lock:
            sock = self._sock
            if sock is None:
                return False
            data = (json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8")
            try:
                sock.sendall(data)
                return True
            except OSError:
                return False

    def _run(self):
        while not self._stop.is_set():
            sock = None
            try:
                sock = socket.create_connection((self.host, self.port), timeout=2.0)
                sock.settimeout(0.3)
                with self._lock:
                    self._sock = sock
                hello = {"v": 1, "kind": "hello", "client_id": self.client_id, "client": "console"}
                sock.sendall((json.dumps(hello, separators=(",", ":")) + "\n").encode("utf-8"))
                buffer = b""
                deadline = time.time() + 3.0
                reply = None
                while time.time() < deadline and not self._stop.is_set():
                    try:
                        chunk = sock.recv(4096)
                    except socket.timeout:
                        continue
                    if not chunk:
                        raise OSError("closed during handshake")
                    buffer += chunk
                    if b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        reply = json.loads(line.decode("utf-8"))
                        break
                if not reply or not reply.get("ok"):
                    raise OSError("handshake rejected: %s" % (reply,))
                self.lease_ms = int(reply.get("lease_ms", HELLO_LEASE_MS))
                self.last_error = ""
                self._set_connected(True)
                last_ping = time.time()
                while not self._stop.is_set():
                    now = time.time()
                    if now - last_ping >= 1.2:
                        if not self._send({"kind": "ping"}):
                            raise OSError("ping send failed")
                        last_ping = now
                    try:
                        chunk = sock.recv(65536)
                    except socket.timeout:
                        continue
                    if not chunk:
                        raise OSError("connection closed by device")
                    buffer += chunk
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        if not line.strip():
                            continue
                        try:
                            msg = json.loads(line.decode("utf-8"))
                        except ValueError:
                            continue
                        if msg.get("kind") == "pong":
                            continue
                        self.last_event = msg
                        if self.on_event:
                            try:
                                self.on_event(msg)
                            except Exception:
                                pass
            except OSError as exc:
                self._set_connected(False, str(exc)[:160])
            except Exception as exc:  # noqa: BLE001
                self._set_connected(False, "%s: %s" % (type(exc).__name__, str(exc)[:120]))
            finally:
                try:
                    if sock is not None:
                        sock.close()
                except OSError:
                    pass
                with self._lock:
                    self._sock = None
                if self.connected:
                    self._set_connected(False, "disconnected")
            if not self._stop.is_set():
                time.sleep(0.4)
