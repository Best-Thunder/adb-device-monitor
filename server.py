#!/usr/bin/env python3
"""ADB device monitor backend.

Polls `adb devices -l` in a background thread and pushes snapshots to the
browser over Server-Sent Events. Standard library only.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

if getattr(sys, "frozen", False):
    BASE = Path(sys.executable).resolve().parent
else:
    BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / "config.json"
INDEX_PATH = BASE / "index.html"

KNOWN_STATES = {
    "device", "offline", "unauthorized", "recovery", "sideload",
    "no_permission", "unknown",
}

STATE_LABELS = {
    "device": "在线 / 可用",
    "offline": "离线",
    "unauthorized": "未授权",
    "recovery": "Recovery",
    "sideload": "Sideload",
    "no_permission": "无权限",
    "unknown": "未知状态",
}


def resolve_adb(path):
    if not path:
        return path
    p = Path(path)
    return str(p if p.is_absolute() else BASE / p)


def find_adb():
    candidates = [
        os.environ.get("ADB_PATH", ""),
        str(BASE / "tools" / "adb.exe"),
        str(BASE / "tools" / "adb"),
        shutil.which("adb") or "",
        r"C:\ADB\platform-tools-latest-windows\platform-tools\adb.exe",
        r"C:\Users\%s\AppData\Local\Android\Sdk\platform-tools\adb.exe" % os.environ.get("USERNAME", ""),
        os.path.expanduser("~/AppData/Local/Android/Sdk/platform-tools/adb.exe"),
        "/usr/bin/adb",
        "/usr/local/bin/adb",
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return path
    return "adb"


def load_config():
    cfg = {"adb_path": find_adb(), "interval_ms": 500}
    try:
        if CONFIG_PATH.is_file():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if data.get("adb_path"):
                cfg["adb_path"] = resolve_adb(data["adb_path"])
            if isinstance(data.get("interval_ms"), int):
                cfg["interval_ms"] = max(100, min(5000, data["interval_ms"]))
    except Exception:
        pass
    return cfg


class Poller:
    def __init__(self, cfg):
        self.adb_path = cfg["adb_path"]
        self.interval_ms = cfg["interval_ms"]
        self.lock = threading.Condition()
        self.seq = 0
        self.snapshot = self._empty_snapshot("正在初始化...")
        self.since = {}
        self.prev_states = {}
        self.events = []
        self.running = True
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def _empty_snapshot(self, error=None):
        return {
            "seq": 0,
            "timestamp": time.time(),
            "time_str": time.strftime("%H:%M:%S", time.localtime()),
            "adb_path": self.adb_path,
            "interval_ms": self.interval_ms,
            "server_ok": error is None,
            "error": error,
            "raw": "",
            "counts": {"total": 0, "online": 0, "offline": 0, "unauthorized": 0, "other": 0},
            "devices": [],
            "events": [],
        }

    def start(self):
        self.thread.start()

    def configure(self, adb_path=None, interval_ms=None):
        with self.lock:
            if adb_path is not None:
                self.adb_path = resolve_adb(adb_path)
                self.since.clear()
                self.prev_states.clear()
            if interval_ms is not None:
                self.interval_ms = max(100, min(5000, int(interval_ms)))
            try:
                CONFIG_PATH.write_text(
                    json.dumps(
                        {"adb_path": self.adb_path, "interval_ms": self.interval_ms},
                        ensure_ascii=False, indent=2,
                    ),
                    encoding="utf-8",
                )
            except Exception:
                pass
            self.lock.notify_all()

    def wait_for_update(self, last_seq, timeout=10):
        with self.lock:
            while self.seq <= last_seq and self.running:
                if not self.lock.wait(timeout):
                    return None
            if self.seq <= last_seq:
                return None
            return self.snapshot

    def get_snapshot(self):
        with self.lock:
            return self.snapshot

    def _sync_external_config(self):
        """Pick up interval/path changes made by the floating widget."""
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            ms = int(data.get("interval_ms", 0))
            path = data.get("adb_path", "")
            if ms and ms != self.interval_ms:
                self.interval_ms = max(100, min(5000, ms))
            if path and resolve_adb(path) != self.adb_path:
                self.adb_path = resolve_adb(path)
                self.since.clear()
                self.prev_states.clear()
        except Exception:
            pass

    def _loop(self):
        while self.running:
            started = time.monotonic()
            self._sync_external_config()
            try:
                snap = self._poll()
            except Exception as exc:
                snap = self._empty_snapshot(f"{type(exc).__name__}: {exc}")
            with self.lock:
                self.seq += 1
                snap["seq"] = self.seq
                self.snapshot = snap
                self.lock.notify_all()
            elapsed = time.monotonic() - started
            time.sleep(max(0.02, self.interval_ms / 1000.0 - elapsed))

    def _poll(self):
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [self.adb_path, "devices", "-l"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5, creationflags=creation_flags,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        devices, states = [], {}

        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if not line or line.lower().startswith("list of devices"):
                continue
            parts = re.split(r"\s+", line, maxsplit=2)
            if len(parts) < 2:
                continue
            serial, state = parts[0], parts[1].lower().strip()
            if state in ("no", "no:") or "permissions" in line.lower()[:60]:
                state = "no_permission"
            if state not in KNOWN_STATES:
                continue
            meta = {}
            if len(parts) == 3:
                for key, value in re.findall(r"([A-Za-z_]+):([^\s]+)", parts[2]):
                    meta[key.lower()] = value
            states[serial] = state
            devices.append({
                "serial": serial,
                "state": state,
                "state_label": STATE_LABELS.get(state, state),
                "model": meta.get("model", ""),
                "product": meta.get("product", ""),
                "device": meta.get("device", ""),
                "transport_id": meta.get("transport_id", ""),
                "connection": "Wi-Fi" if ":" in serial else "USB",
            })

        now = time.time()
        for serial in list(self.since):
            if serial not in states:
                self.since.pop(serial, None)
        for serial in states:
            self.since.setdefault(serial, now)

        for serial in states:
            if serial not in self.prev_states:
                self._add_event("接入", serial, "", now)
            elif states[serial] != self.prev_states[serial]:
                self._add_event(
                    "状态变化", serial,
                    f"{STATE_LABELS.get(self.prev_states[serial], self.prev_states[serial])}"
                    f" → {STATE_LABELS.get(states[serial], states[serial])}",
                    now,
                )
        for serial in self.prev_states:
            if serial not in states:
                self._add_event("断开", serial, "", now)
        self.prev_states = states

        counts = {
            "total": len(devices),
            "online": sum(1 for d in devices if d["state"] == "device"),
            "offline": sum(1 for d in devices if d["state"] == "offline"),
            "unauthorized": sum(1 for d in devices if d["state"] == "unauthorized"),
            "other": sum(1 for d in devices if d["state"] not in ("device", "offline", "unauthorized")),
        }
        for device in devices:
            device["since"] = self.since.get(device["serial"], now)

        return {
            "timestamp": now,
            "time_str": time.strftime("%H:%M:%S", time.localtime(now)),
            "adb_path": self.adb_path,
            "interval_ms": self.interval_ms,
            "server_ok": proc.returncode == 0 or "list of devices" in output.lower(),
            "error": None if proc.returncode == 0 else (proc.stderr or "").strip()[:500] or None,
            "raw": output[-4000:],
            "counts": counts,
            "devices": devices,
            "events": list(reversed(self.events[-25:])),
        }

    def _add_event(self, kind, serial, detail, now):
        self.events.append({
            "time": time.strftime("%H:%M:%S", time.localtime(now)),
            "kind": kind,
            "serial": serial,
            "detail": detail,
        })
        if len(self.events) > 60:
            self.events = self.events[-60:]


POLLER = Poller(load_config())


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass  # keep the console clean

    def _send(self, status, body, content_type, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, status=200):
        self._send(status, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            try:
                body = INDEX_PATH.read_text(encoding="utf-8")
            except Exception as exc:
                self._send(500, str(exc), "text/plain; charset=utf-8")
                return
            self._send(200, body, "text/html; charset=utf-8")
        elif path == "/api/devices":
            self._json(POLLER.get_snapshot())
        elif path == "/api/stream":
            self._stream()
        else:
            self._send(404, "Not found", "text/plain; charset=utf-8")

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/floating":
            try:
                flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                if getattr(sys, "frozen", False):
                    cmd = [str(BASE / "floating.exe")]
                else:
                    cmd = [sys.executable, str(BASE / "launch_floating.py")]
                subprocess.Popen(
                    cmd,
                    cwd=str(BASE), creationflags=flags,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                self._json({"ok": True})
            except Exception as exc:
                self._json({"ok": False, "error": str(exc)}, 500)
            return
        if path != "/api/config":
            self._send(404, "Not found", "text/plain; charset=utf-8")
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            adb_path = data.get("adb_path")
            interval = data.get("interval_ms")
            POLLER.configure(
                adb_path=str(adb_path).strip() if adb_path else None,
                interval_ms=interval,
            )
            self._json({"ok": True, "adb_path": POLLER.adb_path, "interval_ms": POLLER.interval_ms})
        except Exception as exc:
            self._json({"ok": False, "error": str(exc)}, 400)

    def _stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        last_seq = POLLER.get_snapshot()["seq"]
        while True:
            snap = POLLER.wait_for_update(last_seq)
            try:
                if snap is None:
                    self.wfile.write(b": ping\n\n")
                else:
                    last_seq = snap["seq"]
                    payload = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
                    self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                break


def pick_server():
    for port in range(8765, 8786):
        try:
            return ThreadingHTTPServer(("127.0.0.1", port), Handler), port
        except OSError:
            continue
    raise RuntimeError("No free port found in 8765-8785")


def main():
    server, port = pick_server()
    server.daemon_threads = True
    POLLER.start()
    try:
        (BASE / "port.txt").write_text(str(port), encoding="utf-8")
    except Exception:
        pass
    url = f"http://127.0.0.1:{port}/"
    print("ADB Device Monitor")
    print(f"  URL     : {url}")
    print(f"  adb     : {POLLER.adb_path}")
    print(f"  interval: {POLLER.interval_ms} ms")
    print("Press Ctrl+C to stop.")
    if "--no-open" not in sys.argv:
        import webbrowser
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        POLLER.running = False
        with POLLER.lock:
            POLLER.lock.notify_all()
        server.server_close()


if __name__ == "__main__":
    main()
