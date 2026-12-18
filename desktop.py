#!/usr/bin/env python3
"""Standalone ADB device monitor.

One process, no browser and no local web server. Contains a normal main
window and an always-on-top floating widget that can be switched between.
"""

import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from pathlib import Path

if getattr(sys, "frozen", False):
    BASE = Path(sys.executable).resolve().parent
else:
    BASE = Path(__file__).resolve().parent
CONFIG_PATH = BASE / "config.json"
ICON_PATH = BASE / "adb_devices.ico"

KNOWN_STATES = {
    "device", "offline", "unauthorized", "recovery", "sideload",
    "no_permission", "unknown",
}
STATE_LABELS = {
    "device": "在线", "offline": "离线", "unauthorized": "未授权",
    "recovery": "Recovery", "sideload": "Sideload",
    "no_permission": "无权限", "unknown": "未知",
}
STATE_COLORS = {
    "device": "#16a34a", "offline": "#dc2626", "unauthorized": "#d97706",
    "recovery": "#d97706", "sideload": "#d97706",
    "no_permission": "#d97706", "unknown": "#64748b",
}
LIGHT_BG = "#f5f7fa"
CARD_BG = "#ffffff"
BORDER = "#e3e8ef"
TEXT = "#1e293b"
MUTED = "#64748b"
DARK_BG = "#111827"
DARK_BAR = "#1f2937"
DARK_CARD = "#182338"
DARK_TEXT = "#e2e8f0"
DARK_MUTED = "#94a3b8"

SINGLETON_SOCKET = None


def find_adb():
    candidates = [
        os.environ.get("ADB_PATH", ""),
        str(BASE / "tools" / "adb.exe"),
        str(BASE / "tools" / "adb"),
        shutil.which("adb") or "",
        r"C:\ADB\platform-tools-latest-windows\platform-tools\adb.exe",
        os.path.expanduser("~/AppData/Local/Android/Sdk/platform-tools/adb.exe"),
        "/usr/bin/adb", "/usr/local/bin/adb",
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return path
    return "adb"


def resolve_path(path):
    if not path:
        return path
    p = Path(path)
    return str(p if p.is_absolute() else BASE / p)


def load_config():
    cfg = {
        "adb_path": find_adb(), "interval_ms": 500,
        "float_x": 60, "float_y": 80, "float_alpha": 0.94,
        "float_topmost": True, "float_collapsed": False,
    }
    try:
        if CONFIG_PATH.is_file():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            for key in cfg:
                if key in data:
                    cfg[key] = data[key]
            cfg["adb_path"] = resolve_path(cfg["adb_path"])
            cfg["interval_ms"] = max(100, min(5000, int(cfg["interval_ms"])))
    except Exception:
        pass
    return cfg


def format_duration(seconds):
    seconds = max(0, int(seconds))
    h, m, s = seconds // 3600, (seconds % 3600) // 60, seconds % 60
    return (f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}")


class Poller:
    """Uses a persistent `adb track-devices` stream instead of spawning adb
    repeatedly. A detailed `adb devices -l` runs only when devices change.
    """

    def __init__(self, cfg):
        self.adb_path = cfg["adb_path"]
        self.interval_ms = cfg["interval_ms"]
        self.lock = threading.Condition()
        self.refresh_lock = threading.Lock()
        self.seq = 0
        self.snapshot = self._empty("正在初始化...")
        self.since = {}
        self.prev_states = {}
        self.events = []
        self.running = True
        self.track_proc = None
        self.refresh_timer = None
        self.thread = threading.Thread(target=self._track_loop, daemon=True)

    def start(self):
        self.thread.start()
        self._refresh()

    def stop(self):
        self.running = False
        with self.lock:
            if self.refresh_timer:
                self.refresh_timer.cancel()
        if self.track_proc and self.track_proc.poll() is None:
            try:
                self.track_proc.terminate()
            except Exception:
                pass

    def get(self):
        with self.lock:
            return self.snapshot

    def configure(self, adb_path=None, interval_ms=None):
        restart = False
        with self.lock:
            if adb_path is not None:
                path = resolve_path(adb_path)
                if path != self.adb_path:
                    self.adb_path = path
                    self.since.clear()
                    self.prev_states.clear()
                    restart = True
            if interval_ms is not None:
                self.interval_ms = max(100, min(5000, int(interval_ms)))
        if restart and self.track_proc and self.track_proc.poll() is None:
            try:
                self.track_proc.terminate()
            except Exception:
                pass

    def _empty(self, error):
        return {
            "seq": 0, "timestamp": time.time(),
            "time_str": time.strftime("%H:%M:%S"),
            "adb_path": self.adb_path, "interval_ms": self.interval_ms,
            "server_ok": error is None, "error": error, "raw": "",
            "counts": {"total": 0, "online": 0, "offline": 0,
                       "unauthorized": 0, "other": 0},
            "devices": [], "events": [],
        }

    def _track_loop(self):
        while self.running:
            try:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                proc = subprocess.Popen(
                    [self.adb_path, "track-devices"],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace",
                    creationflags=flags,
                )
                self.track_proc = proc
                for line in proc.stdout:
                    if not self.running:
                        break
                    if line.strip():
                        self._schedule_refresh()
            except Exception:
                pass
            if not self.running:
                break
            time.sleep(1)

    def _schedule_refresh(self):
        with self.lock:
            if self.refresh_timer:
                self.refresh_timer.cancel()
            self.refresh_timer = threading.Timer(0.06, self._refresh)
            self.refresh_timer.start()

    def _refresh(self):
        with self.refresh_lock:
            try:
                snap = self._poll()
            except Exception as exc:
                snap = self._empty(f"{type(exc).__name__}: {exc}")
            with self.lock:
                self.seq += 1
                snap["seq"] = self.seq
                self.snapshot = snap

    def _add_event(self, kind, serial, detail, now):
        self.events.append({
            "time": time.strftime("%H:%M:%S", time.localtime(now)),
            "kind": kind, "serial": serial, "detail": detail,
        })
        self.events = self.events[-60:]

    def _poll(self):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [self.adb_path, "devices", "-l"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=5, creationflags=flags,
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
            serial, state = parts[0], parts[1].lower()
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
                "serial": serial, "state": state,
                "state_label": STATE_LABELS.get(state, state),
                "model": meta.get("model", ""), "product": meta.get("product", ""),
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
                old = STATE_LABELS.get(self.prev_states[serial], self.prev_states[serial])
                new = STATE_LABELS.get(states[serial], states[serial])
                self._add_event("状态变化", serial, f"{old} → {new}", now)
        for serial in self.prev_states:
            if serial not in states:
                self._add_event("断开", serial, "", now)
        self.prev_states = states

        for device in devices:
            device["since"] = self.since.get(device["serial"], now)
        counts = {
            "total": len(devices),
            "online": sum(1 for d in devices if d["state"] == "device"),
            "offline": sum(1 for d in devices if d["state"] == "offline"),
            "unauthorized": sum(1 for d in devices if d["state"] == "unauthorized"),
            "other": sum(1 for d in devices if d["state"] not in
                         ("device", "offline", "unauthorized")),
        }
        return {
            "timestamp": now, "time_str": time.strftime("%H:%M:%S", time.localtime(now)),
            "adb_path": self.adb_path, "interval_ms": self.interval_ms,
            "server_ok": proc.returncode == 0 or "list of devices" in output.lower(),
            "error": None if proc.returncode == 0 else (proc.stderr or "").strip()[:300] or None,
            "raw": output[-4000:], "counts": counts, "devices": devices,
            "events": list(reversed(self.events[-25:])),
        }


class App:
    def __init__(self, floating_only=False):
        self.cfg = load_config()
        self.poller = Poller(self.cfg)
        self.poller.start()
        self.last_seq = -1
        self.next_flash = 0
        self.last_event_sig = None
        self.last_raw = None
        self.paused = False
        self.latest = None
        self.float = None
        self.float_rows = {}
        self.float_order = []
        self.blink_jobs = {}

        self.root = tk.Tk()
        self.root.title("ADB 设备监视器")
        if ICON_PATH.is_file():
            self.root.iconbitmap(str(ICON_PATH))
        self.root.configure(bg=LIGHT_BG)
        self.root.geometry("960x600")
        self.root.minsize(720, 420)
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self._build_main()
        if floating_only:
            self.open_floating(switch=True)
        self.root.after(100, self.tick)

    # ---------- main window ----------
    def _build_main(self):
        style = ttk.Style()
        style.configure("Treeview", rowheight=26)
        style.configure("Good.Treeview.Item", foreground=STATE_COLORS["device"])

        toolbar = tk.Frame(self.root, bg=LIGHT_BG)
        toolbar.pack(fill="x", padx=14, pady=(12, 8))
        tk.Label(toolbar, text="刷新频率", bg=LIGHT_BG, fg=MUTED).pack(side="left")
        self.rate = ttk.Combobox(toolbar, width=8, state="readonly",
                                 values=["250ms", "500ms", "1s", "2s"])
        self.rate.set(self._rate_text(self.cfg["interval_ms"]))
        self.rate.pack(side="left", padx=6)
        self.rate.bind("<<ComboboxSelected>>", self.on_rate)
        tk.Button(toolbar, text="暂停", command=self.toggle_pause,
                  bg=CARD_BG, fg=TEXT, relief="flat", padx=10).pack(side="left", padx=4)
        tk.Button(toolbar, text="复制全部序列号", command=self.copy_all,
                  bg=CARD_BG, fg=TEXT, relief="flat", padx=10).pack(side="left", padx=4)
        tk.Button(toolbar, text="设置 adb 路径", command=self.set_adb,
                  bg=CARD_BG, fg=TEXT, relief="flat", padx=10).pack(side="left", padx=4)
        tk.Button(toolbar, text="打开悬浮窗", command=self.open_floating,
                  bg="#2563eb", fg="white", relief="flat", padx=12).pack(side="right")

        stats = tk.Frame(self.root, bg=LIGHT_BG)
        stats.pack(fill="x", padx=14)
        self.stat_labels = {}
        for key, name, color in [
            ("total", "设备总数", TEXT), ("online", "在线可用", STATE_COLORS["device"]),
            ("offline", "离线", STATE_COLORS["offline"]),
            ("unauthorized", "未授权 / 其他", STATE_COLORS["unauthorized"]),
        ]:
            box = tk.Frame(stats, bg=CARD_BG, highlightthickness=1, highlightbackground=BORDER)
            box.pack(side="left", fill="x", expand=True, padx=(0, 8))
            tk.Label(box, text=name, bg=CARD_BG, fg=MUTED, font=("Microsoft YaHei", 9)).pack(anchor="w", padx=12, pady=(8, 0))
            lbl = tk.Label(box, text="0", bg=CARD_BG, fg=color,
                           font=("Consolas", 22, "bold"))
            lbl.pack(anchor="w", padx=12, pady=(0, 8))
            self.stat_labels[key] = lbl

        self.banner = tk.Label(self.root, text="", bg="#fee2e2", fg="#991b1b",
                               font=("Microsoft YaHei", 9))
        self.banner.pack(fill="x", padx=14)

        paned = ttk.PanedWindow(self.root, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=14, pady=8)

        left = ttk.Frame(paned)
        cols = ("state", "serial", "model", "transport", "conn", "duration")
        self.tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse")
        for col, text, width in [
            ("state", "状态", 70), ("serial", "序列号", 190),
            ("model", "型号", 120), ("transport", "transport", 85),
            ("conn", "连接", 60), ("duration", "已连接", 90),
        ]:
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor="w")
        for state, color in STATE_COLORS.items():
            self.tree.tag_configure(state, foreground=color)
        scroll = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(fill="both", expand=True, side="left")
        scroll.pack(side="right", fill="y")
        paned.add(left, weight=3)

        right = ttk.Frame(paned)
        tk.Label(right, text="状态变化记录", font=("Microsoft YaHei", 10, "bold")).pack(anchor="w")
        self.event_tree = ttk.Treeview(right, columns=("time", "kind", "detail"),
                                       show="headings", height=8)
        for col, text, width in [("time", "时间", 70), ("kind", "事件", 70), ("detail", "详情", 200)]:
            self.event_tree.heading(col, text=text)
            self.event_tree.column(col, width=width, anchor="w")
        self.event_tree.pack(fill="both", expand=True)
        tk.Label(right, text="adb 原始输出", font=("Microsoft YaHei", 10, "bold")).pack(anchor="w", pady=(8, 0))
        self.raw_text = tk.Text(right, height=6, wrap="none", bg=CARD_BG, fg=MUTED,
                                font=("Consolas", 9), relief="flat")
        self.raw_text.pack(fill="both", expand=True)
        paned.add(right, weight=2)

        self.status = tk.Label(self.root, text="", bg=LIGHT_BG, fg=MUTED,
                               font=("Microsoft YaHei", 9), anchor="w")
        self.status.pack(fill="x", padx=14, pady=(0, 10))

    @staticmethod
    def _rate_text(ms):
        return f"{ms}ms" if ms < 1000 else f"{ms // 1000}s"

    def on_rate(self, _event=None):
        text = self.rate.get()
        ms = int(text[:-2]) if text.endswith("ms") else int(text[:-1]) * 1000
        self.poller.configure(interval_ms=ms)
        self.cfg["interval_ms"] = ms
        self.save_config()

    def toggle_pause(self):
        self.paused = not self.paused
        self.root.title("ADB 设备监视器" + ("（已暂停）" if self.paused else ""))
        if not self.paused and self.latest:
            self.render_main(self.latest)

    def set_adb(self):
        value = simpledialog.askstring("adb 路径", "输入 adb.exe 的完整路径：",
                                       initialvalue=self.poller.adb_path, parent=self.root)
        if value:
            self.poller.configure(adb_path=value)
            self.cfg["adb_path"] = self.poller.adb_path
            self.save_config()

    def copy_all(self):
        data = self.poller.get()
        text = "\n".join(d["serial"] for d in data["devices"])
        self.copy(text)

    @staticmethod
    def copy(text):
        r = App.root_ref
        if r is None:
            return
        r.clipboard_clear()
        r.clipboard_append(text)

    root_ref = None

    # ---------- floating window ----------
    def open_floating(self, switch=False):
        if self.float is not None and self.float.winfo_exists():
            self.float.deiconify()
        else:
            self.create_floating()
        if switch:
            self.root.iconify()

    def create_floating(self):
        f = tk.Toplevel(self.root)
        f.overrideredirect(True)
        if ICON_PATH.is_file():
            f.iconbitmap(str(ICON_PATH))
        f.configure(bg=DARK_BG)
        f.attributes("-alpha", float(self.cfg.get("float_alpha", 0.94)))
        f.attributes("-topmost", bool(self.cfg.get("float_topmost", True)))
        f.geometry("+%d+%d" % (int(self.cfg["float_x"]), int(self.cfg["float_y"])))
        f.resizable(False, False)
        f.protocol("WM_DELETE_WINDOW", self.quit)

        outer = tk.Frame(f, bg=DARK_BG, highlightthickness=1, highlightbackground="#334155")
        outer.pack(fill="both", expand=True)
        bar = tk.Frame(outer, bg=DARK_BAR, height=30)
        bar.pack(fill="x", side="top")
        bar.pack_propagate(False)
        title = tk.Label(bar, text=" ADB 监视", bg=DARK_BAR, fg=DARK_TEXT,
                         font=("Microsoft YaHei", 10, "bold"))
        title.pack(side="left", padx=10)
        summary = tk.Label(bar, text="-", bg=DARK_BAR, fg=DARK_MUTED,
                           font=("Microsoft YaHei", 9))
        summary.pack(side="left")
        collapse_btn = tk.Button(bar, text="收起", command=self.toggle_collapse,
                                 bd=0, bg=DARK_BAR, fg=DARK_MUTED, activebackground=DARK_BAR,
                                 activeforeground=DARK_TEXT, font=("Microsoft YaHei", 9))
        collapse_btn.pack(side="right", padx=(0, 2))
        tk.Button(bar, text="退出", command=self.quit, bd=0, bg=DARK_BAR,
                  fg=DARK_MUTED, activebackground=DARK_BAR, activeforeground="#ef4444",
                  font=("Microsoft YaHei", 9)).pack(side="right", padx=2)

        body = tk.Frame(outer, bg=DARK_BG)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        self.float_empty = tk.Label(body, text="未检测到设备", bg=DARK_BG, fg=DARK_MUTED,
                                    font=("Microsoft YaHei", 9))
        self.float_error = tk.Label(body, text="adb 异常，请检查路径", bg=DARK_BG, fg="#ef4444",
                                    font=("Microsoft YaHei", 9))
        bottom = tk.Frame(outer, bg=DARK_BAR, height=26)
        bottom.pack(fill="x", side="bottom")
        bottom.pack_propagate(False)
        rate_lbl = tk.Label(bottom, text="", bg=DARK_BAR, fg=DARK_MUTED, font=("Consolas", 9))
        rate_lbl.pack(side="left", padx=10)
        tk.Button(bottom, text="主界面", command=self.show_main, bd=0, bg=DARK_BAR,
                  fg="#93c5fd", activebackground=DARK_BAR, activeforeground="#bfdbfe",
                  font=("Microsoft YaHei", 9)).pack(side="right", padx=3)
        tk.Button(bottom, text="置顶", command=self.toggle_topmost, bd=0, bg=DARK_BAR,
                  fg=DARK_MUTED, activebackground=DARK_BAR, activeforeground=DARK_TEXT,
                  font=("Microsoft YaHei", 9)).pack(side="right", padx=3)

        self.float = f
        self.f_bar = bar
        self.f_title = title
        self.f_summary = summary
        self.f_collapse_btn = collapse_btn
        self.f_body = body
        self.f_bottom = bottom
        self.f_rate = rate_lbl

        menu = tk.Menu(f, tearoff=0, bg=DARK_BAR, fg=DARK_TEXT,
                       activebackground="#334155", activeforeground=DARK_TEXT)
        rates = tk.Menu(menu, tearoff=0, bg=DARK_BAR, fg=DARK_TEXT)
        self.float_rate_var = tk.IntVar(value=self.poller.interval_ms)
        for ms in (250, 500, 1000, 2000):
            rates.add_radiobutton(label=self._rate_text(ms), value=ms,
                                  variable=self.float_rate_var,
                                  command=lambda m=ms: self.set_rate(m))
        menu.add_cascade(label="刷新频率", menu=rates)
        alphas = tk.Menu(menu, tearoff=0, bg=DARK_BAR, fg=DARK_TEXT)
        for value in (1.0, 0.94, 0.85, 0.7):
            alphas.add_command(label="%d%%" % (value * 100),
                               command=lambda v=value: self.set_alpha(v))
        menu.add_cascade(label="透明度", menu=alphas)
        menu.add_separator()
        menu.add_command(label="置顶开关", command=self.toggle_topmost)
        menu.add_command(label="展开 / 收起", command=self.toggle_collapse)
        menu.add_command(label="返回主界面", command=self.show_main)
        menu.add_separator()
        menu.add_command(label="退出程序", command=self.quit)
        f.bind("<Button-3>", lambda e: (menu.tk_popup(e.x_root, e.y_root), menu.grab_release()))
        self.float_menu = menu
        self.bind_drag_tree(outer)
        if self.cfg.get("float_collapsed"):
            self.apply_collapsed(True)
        self.last_seq = -1

    def bind_drag(self, widget):
        widget.bind("<ButtonPress-1>", self.start_drag, add="+")
        widget.bind("<B1-Motion>", self.on_drag, add="+")
        widget.bind("<ButtonRelease-1>", self.end_drag, add="+")

    def bind_drag_tree(self, widget):
        self.bind_drag(widget)
        for child in widget.winfo_children():
            self.bind_drag_tree(child)

    def start_drag(self, event):
        if isinstance(event.widget, tk.Button):
            return
        self.drag = (event.x_root, event.y_root,
                     self.float.winfo_x(), self.float.winfo_y(), False)

    def on_drag(self, event):
        if not getattr(self, "drag", None):
            return
        dx, dy = event.x_root - self.drag[0], event.y_root - self.drag[1]
        if not self.drag[4] and abs(dx) + abs(dy) < 3:
            return
        self.drag = (self.drag[0], self.drag[1], self.drag[2], self.drag[3], True)
        self.float.geometry("+%d+%d" % (self.drag[2] + dx, self.drag[3] + dy))

    def end_drag(self, _event):
        if getattr(self, "drag", None) and self.drag[4]:
            self.cfg["float_x"], self.cfg["float_y"] = self.float.winfo_x(), self.float.winfo_y()
            self.save_config()
        self.drag = None

    def toggle_topmost(self):
        self.cfg["float_topmost"] = not bool(self.cfg.get("float_topmost"))
        self.float.attributes("-topmost", self.cfg["float_topmost"])
        self.save_config()

    def set_alpha(self, value):
        self.cfg["float_alpha"] = float(value)
        self.float.attributes("-alpha", self.cfg["float_alpha"])
        self.save_config()

    def set_rate(self, ms):
        self.poller.configure(interval_ms=ms)
        self.cfg["interval_ms"] = ms
        self.rate.set(self._rate_text(ms))
        self.float_rate_var.set(ms)
        self.save_config()

    def toggle_collapse(self):
        self.apply_collapsed(not bool(self.cfg.get("float_collapsed")))

    def apply_collapsed(self, collapsed):
        self.cfg["float_collapsed"] = bool(collapsed)
        x, y = self.float.winfo_x(), self.float.winfo_y()
        if collapsed:
            self.f_body.pack_forget()
            self.f_bottom.pack_forget()
            self.f_collapse_btn.config(text="展开")
            self.f_title.config(text=" ADB 监视 (已收起)")
            self.float.geometry(f"270x30+{x}+{y}")
        else:
            self.f_body.pack(fill="both", expand=True)
            self.f_bottom.pack(fill="x", side="bottom")
            self.f_collapse_btn.config(text="收起")
            self.f_title.config(text=" ADB 监视")
            rows = max(1, len(self.float_rows))
            height = min(56 + rows * 54, 630)
            self.float.geometry(f"270x{height}+{x}+{y}")
        self.save_config()

    def show_main(self):
        if self.float is not None:
            self.float.withdraw()
        self.root.deiconify()
        self.root.state("normal")

    # ---------- floating rendering ----------
    def make_float_row(self):
        row = tk.Frame(self.f_body, bg=DARK_CARD)
        dot = tk.Label(row, text="●", bg=DARK_CARD, font=("Consolas", 10))
        dot.pack(side="left", padx=(7, 4))
        left = tk.Frame(row, bg=DARK_CARD)
        left.pack(side="left", fill="x", expand=True)
        name = tk.Label(left, text="", bg=DARK_CARD, fg=DARK_TEXT, font=("Consolas", 10))
        name.pack(anchor="w")
        model = tk.Label(left, text="", bg=DARK_CARD, fg=DARK_MUTED, font=("Microsoft YaHei", 8))
        model.pack(anchor="w")
        transport = tk.Label(left, text="", bg=DARK_CARD, fg=DARK_MUTED, font=("Consolas", 8))
        transport.pack(anchor="w")
        state = tk.Label(row, text="", bg=DARK_CARD, font=("Microsoft YaHei", 9))
        state.pack(side="right", padx=8)
        self.bind_drag_tree(row)
        return {"row": row, "dot": dot, "name": name, "model": model,
                "transport": transport, "state": state, "color": "", "job": None}

    @staticmethod
    def set_text(widget, text):
        if widget.cget("text") != text:
            widget.config(text=text)

    def update_float_row(self, refs, device):
        color = STATE_COLORS.get(device["state"], STATE_COLORS["unknown"])
        serial = device["serial"]
        short = serial if len(serial) <= 15 else serial[:7] + "…" + serial[-5:]
        if refs["color"] != color:
            if refs["job"]:
                refs["job"].cancel()
                refs["job"] = None
            refs["color"] = color
            refs["dot"].config(fg=color)
            refs["state"].config(fg=color)
        self.set_text(refs["state"], device["state_label"])
        self.set_text(refs["name"], short)
        self.set_text(refs["model"], device["model"] or device["product"] or "-")
        self.set_text(refs["transport"], "transport: " + (device["transport_id"] or "-"))

    def flash_online(self, refs):
        job = refs.get("job")
        if job:
            job.cancel()
        refs["state"].config(fg=DARK_CARD)  # invisible, but keeps its space
        refs["job"] = self.root.after(80, lambda: self._restore_online(refs))

    def _restore_online(self, refs):
        refs["job"] = None
        try:
            if refs["color"] == STATE_COLORS["device"]:
                refs["state"].config(fg=STATE_COLORS["device"])
        except tk.TclError:
            pass

    def render_float(self, snap):
        if self.float is None or not self.float.winfo_exists() or self.cfg.get("float_collapsed"):
            return
        counts = snap["counts"]
        self.set_text(self.f_summary, "%d 在线 / %d 台" % (counts["online"], counts["total"]))
        self.set_text(self.f_rate, "%s · %dms" %
                      (time.strftime("%H:%M:%S"), self.poller.interval_ms))
        broken = bool(snap["error"]) or not snap["server_ok"]
        devices = [] if broken else snap["devices"][:10]
        serials = [d["serial"] for d in devices]

        for serial in list(self.float_rows):
            if serial not in serials:
                refs = self.float_rows.pop(serial)
                if refs["job"]:
                    refs["job"].cancel()
                refs["row"].grid_forget()
                refs["row"].destroy()
        reordered = serials != self.float_order
        for index, device in enumerate(devices):
            refs = self.float_rows.get(device["serial"])
            if refs is None:
                refs = self.make_float_row()
                self.float_rows[device["serial"]] = refs
                reordered = True
            self.update_float_row(refs, device)
            if reordered:
                refs["row"].grid(row=index, column=0, sticky="ew", padx=6, pady=2)
        self.float_order = serials

        rows = max(1, len(devices))
        if rows != getattr(self, "float_rows_count", None):
            self.float_rows_count = rows
            if not self.cfg.get("float_collapsed"):
                x, y = self.float.winfo_x(), self.float.winfo_y()
                height = min(56 + rows * 54, 630)
                self.float.geometry(f"270x{height}+{x}+{y}")

        self.float_empty.grid_forget()
        self.float_error.grid_forget()
        if broken:
            self.float_error.grid(row=0, column=0, sticky="w", padx=10, pady=6)
        elif not devices:
            self.float_empty.grid(row=0, column=0, sticky="w", padx=10, pady=8)

        for device in devices:
            if device["state"] == "device":
                self.flash_online(self.float_rows[device["serial"]])

    # ---------- main rendering ----------
    def render_main(self, snap):
        counts = snap["counts"]
        self.stat_labels["total"].config(text=counts["total"])
        self.stat_labels["online"].config(text=counts["online"])
        self.stat_labels["offline"].config(text=counts["offline"])
        self.stat_labels["unauthorized"].config(text=counts["unauthorized"] + counts["other"])
        if snap["error"] or not snap["server_ok"]:
            self.banner.config(text="adb 异常: " + (snap["error"] or "请检查 adb server"))
            self.banner.pack(fill="x", padx=14)
        else:
            self.banner.pack_forget()

        now = time.time()
        desired = set()
        for d in snap["devices"]:
            iid = d["serial"]
            desired.add(iid)
            values = (d["state_label"], iid, d["model"] or "-",
                      d["transport_id"] or "-", d["connection"],
                      format_duration(now - d["since"]))
            if self.tree.exists(iid):
                self.tree.item(iid, values=values, tags=(d["state"],))
            else:
                self.tree.insert("", "end", iid=iid, values=values, tags=(d["state"],))
        for iid in set(self.tree.get_children()) - desired:
            self.tree.delete(iid)

        sig = tuple((e["time"], e["kind"], e["serial"], e["detail"]) for e in snap["events"])
        if sig != self.last_event_sig:
            self.last_event_sig = sig
            for iid in self.event_tree.get_children():
                self.event_tree.delete(iid)
            for e in snap["events"]:
                self.event_tree.insert("", "end", values=(e["time"], e["kind"], e["detail"]))

        if snap["raw"] != self.last_raw:
            self.last_raw = snap["raw"]
            self.raw_text.delete("1.0", "end")
            self.raw_text.insert("1.0", snap["raw"])

        self.status.config(text=f"adb: {snap['adb_path']}    最近更新: {snap['time_str']}    轮询次数: {snap['seq']}")

    def tick(self):
        try:
            snap = self.poller.get()
            if not self.paused:
                if snap["seq"] != self.last_seq:
                    self.last_seq = snap["seq"]
                    self.latest = snap
                    self.render_main(snap)
                now_mono = time.monotonic()
                if now_mono >= self.next_flash:
                    self.next_flash = now_mono + self.poller.interval_ms / 1000.0
                    if self.latest:
                        self.render_float(self.latest)
                    self.update_durations()
        except Exception as exc:
            self.status.config(text="刷新异常: %s" % type(exc).__name__)
        self.root.after(60, self.tick)

    def update_durations(self):
        if not self.latest:
            return
        now = time.time()
        for d in self.latest["devices"]:
            if self.tree.exists(d["serial"]):
                values = list(self.tree.item(d["serial"], "values"))
                values[5] = format_duration(now - d["since"])
                self.tree.item(d["serial"], values=values)

    def save_config(self):
        try:
            CONFIG_PATH.write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def quit(self):
        self.poller.stop()
        self.save_config()
        if SINGLETON_SOCKET:
            try:
                SINGLETON_SOCKET.close()
            except Exception:
                pass
        self.root.destroy()


def acquire_singleton():
    global SINGLETON_SOCKET
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 8766))
        sock.listen(1)
        SINGLETON_SOCKET = sock
        return True
    except OSError:
        sock.close()
        return False


def main():
    if not acquire_singleton():
        return
    floating_only = "--floating" in sys.argv
    app = App(floating_only=floating_only)
    App.root_ref = app.root
    app.root.mainloop()


if __name__ == "__main__":
    main()
