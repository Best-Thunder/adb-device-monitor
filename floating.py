#!/usr/bin/env python3
"""Compact always-on-top ADB status widget.

Uses the same poller as server.py, but renders a small Tkinter window that
stays above other windows. Can be dragged, collapsed, and configured.
"""

import json
import os
import socket
import sys
import tkinter as tk
import webbrowser
from pathlib import Path

if getattr(sys, "frozen", False):
    BASE = Path(sys.executable).resolve().parent
else:
    BASE = Path(__file__).resolve().parent
if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(BASE))
from server import Poller, load_config, resolve_adb  # noqa: E402

FLOAT_CONFIG = BASE / "floating_config.json"


def get_port():
    try:
        return int((BASE / "port.txt").read_text(encoding="utf-8").strip())
    except Exception:
        return 8765

BG = "#111827"
BAR = "#1f2937"
CARD = "#182338"
TEXT = "#e2e8f0"
MUTED = "#94a3b8"
GREEN = "#22c55e"
RED = "#ef4444"
AMBER = "#f59e0b"
SLATE = "#64748b"

STATE_STYLE = {
    "device": (GREEN, "在线"),
    "offline": (RED, "离线"),
    "unauthorized": (AMBER, "未授权"),
    "recovery": (AMBER, "Recovery"),
    "sideload": (AMBER, "Sideload"),
    "no_permission": (AMBER, "无权限"),
}


def load_float_config():
    cfg = {"topmost": True, "alpha": 0.94, "collapsed": False, "x": 60, "y": 80}
    try:
        if FLOAT_CONFIG.is_file():
            cfg.update(json.loads(FLOAT_CONFIG.read_text(encoding="utf-8")))
    except Exception:
        pass
    return cfg


def save_float_config(cfg):
    try:
        FLOAT_CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


class Widget:
    def __init__(self):
        self.cfg = load_float_config()
        self.poller = Poller(load_config())
        self.poller.start()
        self.last_seq = -1
        self.drag = None
        self.sync_tick = 0

        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.configure(bg=BG)
        self.root.attributes("-alpha", float(self.cfg.get("alpha", 0.94)))
        self.root.attributes("-topmost", bool(self.cfg.get("topmost", True)))
        self.root.geometry("+%d+%d" % (int(self.cfg["x"]), int(self.cfg["y"])))
        self.root.resizable(False, False)

        self.menu = tk.Menu(self.root, tearoff=0, bg=BAR, fg=TEXT,
                            activebackground="#334155", activeforeground=TEXT)
        self._build_menu()
        self.root.bind("<Button-3>", self.show_menu)

        self.outer = tk.Frame(self.root, bg=BG, highlightthickness=1, highlightbackground="#334155")
        self.outer.pack(fill="both", expand=True)

        self.top = tk.Frame(self.outer, bg=BAR, height=30)
        self.top.pack(fill="x", side="top")
        self.top.pack_propagate(False)
        self._bind_drag(self.top)

        self.title = tk.Label(self.top, text=" ADB 监视", bg=BAR, fg=TEXT,
                              font=("Microsoft YaHei", 10, "bold"))
        self.title.pack(side="left", padx=(10, 2))
        self.summary = tk.Label(self.top, text="-", bg=BAR, fg=MUTED,
                                font=("Microsoft YaHei", 9))
        self.summary.pack(side="left")
        self.collapse_btn = tk.Button(self.top, text="收起", command=self.toggle_collapse,
                                      bd=0, bg=BAR, fg=MUTED, activebackground=BAR,
                                      activeforeground=TEXT, font=("Microsoft YaHei", 9))
        self.collapse_btn.pack(side="right", padx=(0, 2))
        self.close_btn = tk.Button(self.top, text="关闭", command=self.root.destroy,
                                   bd=0, bg=BAR, fg=MUTED, activebackground=BAR,
                                   activeforeground="#ef4444", font=("Microsoft YaHei", 9))
        self.close_btn.pack(side="right", padx=2)

        self.body = tk.Frame(self.outer, bg=BG)
        self.body.pack(fill="both", expand=True)
        self.body.columnconfigure(0, weight=1)
        self.rows = {}
        self.row_order = []
        self.empty_label = tk.Label(self.body, text="未检测到设备", bg=BG, fg=MUTED,
                                    font=("Microsoft YaHei", 9))
        self.error_label = tk.Label(self.body, text="adb 异常，请检查路径", bg=BG, fg=RED,
                                    font=("Microsoft YaHei", 9))
        self.more_label = tk.Label(self.body, text="", bg=BG, fg=MUTED,
                                   font=("Microsoft YaHei", 8))

        self.bottom = tk.Frame(self.outer, bg=BAR, height=26)
        self.bottom.pack(fill="x", side="bottom")
        self.bottom.pack_propagate(False)

        self.rate_label = tk.Label(self.bottom, text="", bg=BAR, fg=MUTED,
                                   font=("Consolas", 9))
        self.rate_label.pack(side="left", padx=10)
        tk.Button(self.bottom, text="置顶", command=self.toggle_topmost,
                  bd=0, bg=BAR, fg=MUTED, activebackground=BAR, activeforeground=TEXT,
                  font=("Microsoft YaHei", 9)).pack(side="right", padx=3)
        tk.Button(self.bottom, text="详细", command=self.open_full,
                  bd=0, bg=BAR, fg="#93c5fd", activebackground=BAR, activeforeground="#bfdbfe",
                  font=("Microsoft YaHei", 9)).pack(side="right", padx=3)

        self.bind_tree(self.body)

        if self.cfg.get("collapsed"):
            self.apply_collapsed(True)
        self.tick()

    def _bind_drag(self, widget):
        widget.bind("<ButtonPress-1>", self.start_drag, add="+")
        widget.bind("<B1-Motion>", self.on_drag, add="+")
        widget.bind("<ButtonRelease-1>", self.end_drag, add="+")

    def start_drag(self, event):
        if isinstance(event.widget, tk.Button):
            return
        self.drag = (event.x_root, event.y_root,
                     self.root.winfo_x(), self.root.winfo_y(), False)

    def on_drag(self, event):
        if not self.drag:
            return
        dx, dy = event.x_root - self.drag[0], event.y_root - self.drag[1]
        if not self.drag[4] and abs(dx) + abs(dy) < 3:
            return
        self.drag = (self.drag[0], self.drag[1], self.drag[2], self.drag[3], True)
        self.root.geometry("+%d+%d" % (self.drag[2] + dx, self.drag[3] + dy))

    def end_drag(self, event):
        if self.drag and self.drag[4]:
            self.cfg["x"], self.cfg["y"] = self.root.winfo_x(), self.root.winfo_y()
            save_float_config(self.cfg)
        self.drag = None

    def bind_tree(self, widget):
        self._bind_drag(widget)
        for child in widget.winfo_children():
            self.bind_tree(child)

    @staticmethod
    def set_text(widget, text):
        if widget.cget("text") != text:
            widget.config(text=text)

    def toggle_collapse(self):
        self.apply_collapsed(not self.cfg.get("collapsed"))

    def apply_collapsed(self, collapsed):
        self.cfg["collapsed"] = bool(collapsed)
        if collapsed:
            self.body.pack_forget()
            self.bottom.pack_forget()
            self.collapse_btn.config(text="展开")
            self.title.config(text=" ADB 监视 (已收起)")
            self.root.geometry("270x30")
        else:
            self.body.pack(fill="both", expand=True)
            self.bottom.pack(fill="x", side="bottom")
            self.collapse_btn.config(text="收起")
            self.title.config(text=" ADB 监视")
            self.redraw(self.poller.get_snapshot(), force=True)
        save_float_config(self.cfg)

    def toggle_topmost(self):
        self.cfg["topmost"] = not bool(self.cfg.get("topmost"))
        self.root.attributes("-topmost", self.cfg["topmost"])
        save_float_config(self.cfg)

    def set_alpha(self, value):
        self.cfg["alpha"] = float(value)
        self.root.attributes("-alpha", self.cfg["alpha"])
        save_float_config(self.cfg)

    def open_full(self):
        try:
            webbrowser.open(f"http://127.0.0.1:{get_port()}/")
        except Exception:
            pass

    def _build_menu(self):
        rate = tk.Menu(self.menu, tearoff=0, bg=BAR, fg=TEXT,
                       activebackground="#334155", activeforeground=TEXT)
        self.rate_var = tk.IntVar(value=self.poller.interval_ms)
        for ms in (250, 500, 1000, 2000):
            rate.add_radiobutton(
                label=("%dms" % ms if ms < 1000 else "%ds" % (ms // 1000)),
                value=ms, variable=self.rate_var,
                command=lambda m=ms: self.set_rate(m),
            )
        self.menu.add_cascade(label="刷新频率", menu=rate)

        alpha = tk.Menu(self.menu, tearoff=0, bg=BAR, fg=TEXT,
                        activebackground="#334155", activeforeground=TEXT)
        for value in (1.0, 0.94, 0.85, 0.7):
            alpha.add_command(label="%d%%" % (value * 100), command=lambda v=value: self.set_alpha(v))
        self.menu.add_cascade(label="透明度", menu=alpha)

        self.menu.add_separator()
        self.menu.add_command(label="置顶开关", command=self.toggle_topmost)
        self.menu.add_command(label="展开 / 收起", command=self.toggle_collapse)
        self.menu.add_command(label="打开详细面板", command=self.open_full)
        self.menu.add_separator()
        self.menu.add_command(label="退出", command=self.root.destroy)

    def set_rate(self, ms):
        self.poller.configure(interval_ms=ms)
        self.rate_var.set(ms)

    def show_menu(self, event):
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def sync_config(self):
        """Pick up changes made in the web dashboard (interval / adb path)."""
        try:
            data = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
            ms = int(data.get("interval_ms", 0))
            path = data.get("adb_path", "")
            if ms and ms != self.poller.interval_ms:
                self.poller.interval_ms = ms
                self.rate_var.set(ms)
            if path and resolve_adb(path) != self.poller.adb_path:
                self.poller.adb_path = resolve_adb(path)
                self.poller.since.clear()
                self.poller.prev_states.clear()
        except Exception:
            pass

    def make_row(self):
        """Create a row once; afterwards only its text/colors are updated."""
        row = tk.Frame(self.body, bg=CARD)
        dot = tk.Label(row, text="●", bg=CARD, font=("Consolas", 10))
        dot.pack(side="left", padx=(7, 4))
        left = tk.Frame(row, bg=CARD)
        left.pack(side="left", fill="x", expand=True)
        name = tk.Label(left, text="", bg=CARD, fg=TEXT, font=("Consolas", 10))
        name.pack(anchor="w")
        model = tk.Label(left, text="", bg=CARD, fg=MUTED, font=("Microsoft YaHei", 8))
        model.pack(anchor="w")
        transport = tk.Label(left, text="", bg=CARD, fg=MUTED, font=("Consolas", 8))
        transport.pack(anchor="w")
        state = tk.Label(row, text="", bg=CARD, font=("Microsoft YaHei", 9))
        state.pack(side="right", padx=8)
        self.bind_tree(row)
        return {"row": row, "dot": dot, "name": name, "model": model,
                "transport": transport, "state": state,
                "state_text": "", "color": "", "state_job": None}

    def update_row(self, refs, device):
        color, label = STATE_STYLE.get(device["state"], (SLATE, device["state_label"]))
        serial = device["serial"]
        short = serial if len(serial) <= 15 else serial[:7] + "…" + serial[-5:]
        refs["state_text"] = label
        if refs.get("color") != color:
            if refs.get("state_job"):
                refs["state_job"].cancel()
                refs["state_job"] = None
            refs["color"] = color
            refs["dot"].config(fg=color)
            if refs["state"] is not None:
                refs["state"].config(fg=color)
        if refs["state"] is not None:
            self.set_text(refs["state"], label)
        self.set_text(refs["name"], short)
        self.set_text(refs["model"], device["model"] or device["product"] or "-")
        self.set_text(refs["transport"], "transport: " + (device["transport_id"] or "-"))

    def flash_state(self, refs):
        """Hide the text visually (same color as background) without changing size."""
        job = refs.get("state_job")
        if job:
            job.cancel()
        if refs["state"] is not None:
            try:
                refs["state"].config(fg=CARD)
            except tk.TclError:
                pass
        refs["state_job"] = self.root.after(80, lambda: self._restore_state(refs))

    def _restore_state(self, refs):
        refs["state_job"] = None
        if refs["state"] is None:
            return
        try:
            if refs.get("color") == GREEN:
                refs["state"].config(fg=GREEN)
        except tk.TclError:
            pass

    def redraw(self, snap, force=False):
        if not force and snap["seq"] == self.last_seq:
            return
        self.last_seq = snap["seq"]
        counts = snap["counts"]
        self.set_text(self.summary, "%d 在线 / %d 台" % (counts["online"], counts["total"]))
        self.set_text(self.rate_label, "%s · %dms" % (snap["time_str"], snap["interval_ms"]))

        broken = bool(snap["error"]) or not snap["server_ok"]
        devices = [] if broken else snap["devices"][:10]
        serials = [d["serial"] for d in devices]

        # Remove only rows for devices that actually disappeared.
        for serial in list(self.rows):
            if serial not in serials:
                refs = self.rows.pop(serial)
                if refs.get("state_job"):
                    refs["state_job"].cancel()
                refs["row"].grid_forget()
                refs["row"].destroy()

        reordered = serials != self.row_order
        for index, device in enumerate(devices):
            refs = self.rows.get(device["serial"])
            if refs is None:
                refs = self.make_row()
                self.rows[device["serial"]] = refs
                reordered = True
            self.update_row(refs, device)
            if reordered:
                refs["row"].grid(row=index, column=0, sticky="ew", padx=6, pady=2)
        self.row_order = serials

        # On each new status, the "online" text disappears then reappears.
        for device in devices:
            if device["state"] == "device":
                self.flash_state(self.rows[device["serial"]])

        self.empty_label.grid_forget()
        self.error_label.grid_forget()
        self.more_label.grid_forget()
        if broken:
            self.error_label.grid(row=0, column=0, sticky="w", padx=10, pady=6)
        elif not devices:
            self.empty_label.grid(row=0, column=0, sticky="w", padx=10, pady=8)
        else:
            extra = len(snap["devices"]) - len(devices)
            if extra > 0:
                self.set_text(self.more_label, "还有 %d 台，详见完整面板" % extra)
                self.more_label.grid(row=len(devices), column=0, sticky="w", padx=10, pady=2)

    def tick(self):
        try:
            self.sync_tick += 1
            if self.sync_tick % 16 == 0:  # about every 2 seconds
                self.sync_config()
            if not self.cfg.get("collapsed"):
                self.redraw(self.poller.get_snapshot())
            else:
                snap = self.poller.get_snapshot()
                self.set_text(self.summary, "%d 在线 / %d 台" %
                              (snap["counts"]["online"], snap["counts"]["total"]))
        except Exception as exc:
            self.summary.config(text="刷新异常: %s" % type(exc).__name__)
        self.root.after(120, self.tick)

    def run(self):
        self.root.mainloop()


SINGLETON_SOCKET = None


def acquire_singleton():
    """Only one floating widget at a time."""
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


if __name__ == "__main__":
    if not acquire_singleton():
        sys.exit(0)
    Widget().run()
