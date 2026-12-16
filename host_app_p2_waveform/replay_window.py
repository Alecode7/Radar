"""Offline SLEEP inspection; seeking never feeds the dashboard's accumulators."""
from __future__ import annotations

from collections import deque
from datetime import datetime
import math
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import ttk

if __package__:
    from .monitor_dashboard import MonitorDashboard
    from .parsers import SleepStatus, parse_sleep_line
else:
    from monitor_dashboard import MonitorDashboard
    from parsers import SleepStatus, parse_sleep_line


class ReplayWindow(tk.Toplevel):
    """Read a log in a worker, aggregate once, then inspect individual samples.

    ``ReplayWindow(master, path)`` owns its dashboard, queue, worker stop event,
    and Tk callbacks. It never connects to a device or writes to the source log.
    Playback divides timestamp intervals by 1x/10x/60x without skipping rows.
    Log gaps over ten seconds wait at most one second; timestamps stay intact.
    """

    _CHUNK_SIZE = 200
    _GAP_THRESHOLD_S = 10
    _MAX_GAP_WAIT_MS = 1000

    def __init__(self, master, path: Path):
        super().__init__(master)
        self.path = Path(path)
        self.title(f"OFFLINE · 日志回放 · {self.path.name}")
        self.geometry("1100x850")
        self.minsize(780, 560)
        self._closed = False
        self._stop = threading.Event()
        self._queue = queue.Queue(maxsize=1)
        self._callbacks = set()
        self._play_callback = None
        self._playing = False
        self._ready = False
        self._index = -1
        self._loaded_rows = []
        self._load_index = 0
        self._skipped = 0
        self._samples: list[tuple[float, SleepStatus]] = []
        self._table_buckets = []
        self._table_index = 0
        self._summary = {"count": 0, "first": None, "last": None,
                         "gaps_gt10": 0, "bed_samples": 0,
                         "breath_valid_samples": 0, "hr_samples": 0}
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        banner = ttk.Frame(self, padding=(14, 10))
        banner.grid(row=0, column=0, sticky="ew")
        banner.grid_columnconfigure(0, weight=1)
        source = ttk.Label(banner, text=f"OFFLINE · 离线回放 · {self.path.name}",
                           font=("Microsoft YaHei UI", 12, "bold"),
                           justify="left", wraplength=1000)
        source.grid(row=0, column=0, sticky="w")
        notice = ttk.Label(banner, text="仅回放 SLEEP 状态；不重建心率或缺失的 X/Y/Z 坐标。统计与时间线始终覆盖整份日志。",
                           justify="left", wraplength=1000)
        notice.grid(row=1, column=0, sticky="w", pady=(4, 0))
        banner.bind("<Configure>", lambda e: (
            source.configure(wraplength=max(200, e.width - 28)),
            notice.configure(wraplength=max(200, e.width - 28))))
        self.message = tk.StringVar(self, value="正在后台读取日志…")
        ttk.Label(banner, textvariable=self.message, justify="left",
                  wraplength=1000).grid(row=2, column=0, sticky="w", pady=(6, 0))
        self.progress = ttk.Progressbar(banner, maximum=100)
        self.progress.grid(row=3, column=0, sticky="ew", pady=(6, 0))

        controls = ttk.Frame(self, padding=(14, 0, 14, 8))
        controls.grid(row=1, column=0, sticky="ew")
        controls.grid_columnconfigure(0, weight=1)
        self.sample_label = tk.StringVar(self, value="样本：--")
        ttk.Label(controls, textvariable=self.sample_label).grid(row=0, column=0, sticky="w")
        self.seek_scale = tk.Scale(controls, from_=0, to=1, resolution=1,
                                   orient="horizontal", showvalue=False,
                                   highlightthickness=0, state="disabled",
                                   command=self._on_seek)
        self.seek_scale.grid(row=1, column=0, sticky="ew", pady=(2, 4))
        buttons = ttk.Frame(controls)
        buttons.grid(row=2, column=0, sticky="w")
        self.previous_button = ttk.Button(buttons, text="上一条", command=lambda: self._step(-1))
        self.play_button = ttk.Button(buttons, text="播放", command=self._toggle_play)
        self.next_button = ttk.Button(buttons, text="下一条", command=lambda: self._step(1))
        for column, button in enumerate((self.previous_button, self.play_button, self.next_button)):
            button.grid(row=0, column=column, padx=(0, 8))
            button.state(["disabled"])
        ttk.Label(buttons, text="时间倍速").grid(row=0, column=3, padx=(4, 6))
        self.speed = tk.StringVar(self, value="1x")
        self.speed_select = ttk.Combobox(buttons, textvariable=self.speed,
                                        values=("1x", "10x", "60x"), width=5,
                                        state="disabled")
        self.speed_select.grid(row=0, column=4)
        self.speed_select.bind("<<ComboboxSelected>>", self._schedule_next_sample)
        ttk.Label(controls, text="按日志时间播放；超过10秒的中断最多等待1秒，时间线保留原始间隔。",
                  wraplength=700).grid(row=3, column=0, sticky="w", pady=(4, 0))

        self.dashboard = MonitorDashboard(self, replay=True)
        # The live dashboard caps history; offline timelines need every sample.
        self.dashboard._history = deque()
        self.dashboard.grid(row=2, column=0, sticky="nsew")
        self.dashboard.values["quality"].set("OFFLINE · 离线回放 · 不连接设备")
        self.dashboard.values["firmware"].set("数据来源：SLEEP 日志；不重建固件标识或心率")
        self.dashboard.values["night"].set("正在加载整份日志…")
        self.dashboard.values["recording"].set(f"离线来源：{self.path}")
        self._disable_live_actions(self.dashboard.body)

        self._worker = threading.Thread(target=self._load_log,
                                        args=(self.path, self._queue, self._stop),
                                        name="sleep-log-replay", daemon=True)
        self._worker.start()
        self._schedule(50, self._poll_load)

    @staticmethod
    def _disable_live_actions(widget):
        for child in widget.winfo_children():
            if isinstance(child, ttk.Button) and child.cget("text") != "安装信息":
                child.state(["disabled"])
            ReplayWindow._disable_live_actions(child)

    @staticmethod
    def _load_log(path, results, stop):
        """No Tk access here; the loader has no cancellation parameter."""
        try:
            if stop.is_set():
                return
            if not path.is_file():
                raise FileNotFoundError(f"日志文件不存在或不是文件：{path}")
            if __package__:
                from .overnight_recorder import load_sleep_log
            else:
                from overnight_recorder import load_sleep_log
            rows = load_sleep_log(path)  # list[tuple[float, str]]
            result = ("loaded", rows)
        except Exception as exc:
            result = ("error", f"{type(exc).__name__}: {exc}")
        if not stop.is_set():
            results.put_nowait(result)

    def _schedule(self, delay, callback):
        if self._closed:
            return None

        def run():
            self._callbacks.discard(callback_id)
            if not self._closed:
                callback()

        callback_id = self.after(delay, run)
        self._callbacks.add(callback_id)
        return callback_id

    def _cancel(self, callback_id):
        if callback_id is not None:
            self._callbacks.discard(callback_id)
            try:
                self.after_cancel(callback_id)
            except tk.TclError:
                pass

    def _poll_load(self):
        try:
            kind, payload = self._queue.get_nowait()
        except queue.Empty:
            self._schedule(50, self._poll_load)
            return
        if kind == "error":
            self._show_error(f"读取失败：{payload}")
            return
        self._loaded_rows = payload
        if not self._loaded_rows:
            self._show_error("日志为空，或没有可回放的 SLEEP 状态。")
            return
        self._schedule(1, self._populate)

    def _populate(self):
        end = min(self._load_index + self._CHUNK_SIZE, len(self._loaded_rows))
        for row in self._loaded_rows[self._load_index:end]:
            try:
                timestamp, line = row
                timestamp = float(timestamp)
                if not math.isfinite(timestamp):
                    raise ValueError("Invalid timestamp")
                datetime.fromtimestamp(timestamp)
                status = parse_sleep_line(line)
                if status is None:
                    raise ValueError("Invalid SLEEP line")
            except (ValueError, TypeError, OverflowError, OSError):
                self._skipped += 1
                continue
            self._samples.append((timestamp, status))
            self.dashboard.update_status(status, timestamp, redraw=False)
            summary = self._summary
            if summary["first"] is None:
                summary["first"] = timestamp
            if summary["last"] is not None and timestamp - summary["last"] > 10:
                summary["gaps_gt10"] += 1
            summary["last"] = timestamp
            summary["count"] += 1
            summary["bed_samples"] += int(status.in_bed)
            summary["breath_valid_samples"] += int(status.breath_valid)
        self._load_index = end
        self.progress.configure(value=90 * end / len(self._loaded_rows))
        self.message.set(f"正在汇总 SLEEP 状态：{end:,} / {len(self._loaded_rows):,}")
        if end < len(self._loaded_rows):
            self._schedule(1, self._populate)
            return
        self._loaded_rows = []
        if not self._samples:
            self._show_error("日志中没有有效的带时间戳 SLEEP 状态。")
            return
        self.dashboard._summary = dict(self._summary)
        self._table_buckets = sorted(self.dashboard._buckets)
        self._schedule(1, self._populate_table)

    def _populate_table(self):
        end = min(self._table_index + self._CHUNK_SIZE, len(self._table_buckets))
        for bucket in self._table_buckets[self._table_index:end]:
            self.dashboard.refresh_table(bucket)
        self._table_index = end
        self.progress.configure(value=90 + 10 * end / len(self._table_buckets))
        self.message.set(f"正在生成整晚观察表：{end:,} / {len(self._table_buckets):,}")
        if end < len(self._table_buckets):
            self._schedule(1, self._populate_table)
            return
        self._table_buckets = []
        self._ready = True
        self.seek_scale.configure(to=len(self._samples) - 1, state="normal")
        self.speed_select.configure(state="readonly")
        self.play_button.state(["!disabled"])
        self.dashboard.draw_timeline()
        self._select(len(self._samples) - 1)
        skipped = f"；跳过 {self._skipped:,} 条无效记录" if self._skipped else ""
        self.message.set(f"已加载 {len(self._samples):,} 条 SLEEP 状态{skipped}。拖动或逐条查看；整晚统计保持不变。")
        self.progress.configure(value=100)

    def _show_error(self, message):
        self._loaded_rows = []
        self.message.set(message)
        self.progress.configure(value=0)
        self.dashboard.values["night"].set("没有可回放的数据")
        self.dashboard.values["recording"].set(f"离线来源：{self.path}")

    def _select(self, index):
        if self._closed or not self._ready:
            return
        index = max(0, min(int(index), len(self._samples) - 1))
        if index == self._index:
            return
        self._index = index
        timestamp, status = self._samples[index]
        # Do not call update_status: it would count this sample again on seek.
        self.dashboard.status = status
        self.dashboard.status_timestamp = timestamp
        self.dashboard.refresh_values(timestamp)
        self.dashboard.draw_position()
        self.sample_label.set(f"样本 {index + 1:,} / {len(self._samples):,}  ·  "
                              f"{datetime.fromtimestamp(timestamp):%Y-%m-%d %H:%M:%S.%f}"[:-3])
        self.seek_scale.set(index)
        self.previous_button.state(["!disabled"] if index > 0 else ["disabled"])
        self.next_button.state(["!disabled"] if index + 1 < len(self._samples) else ["disabled"])

    def _on_seek(self, value):
        index = int(float(value))
        # Scale.set may also dispatch the command; ignore that feedback.
        if self._ready and index != self._index:
            self._pause()
            self._select(index)

    def _step(self, delta):
        if self._ready:
            self._pause()
            self._select(self._index + delta)

    def _pause(self):
        self._playing = False
        self._cancel(self._play_callback)
        self._play_callback = None
        self.play_button.configure(text="播放")

    def _toggle_play(self):
        if not self._ready:
            return
        if self._playing:
            self._pause()
            return
        if self._index == len(self._samples) - 1:
            self._select(0)
        if len(self._samples) < 2:
            return
        self._playing = True
        self.play_button.configure(text="暂停")
        self._schedule_next_sample()

    def _schedule_next_sample(self, event=None):
        self._cancel(self._play_callback)
        self._play_callback = None
        if not self._playing:
            return
        if self._index >= len(self._samples) - 1:
            self._pause()
            return
        delta = max(0, self._samples[self._index + 1][0] - self._samples[self._index][0])
        speed = {"1x": 1, "10x": 10, "60x": 60}.get(self.speed.get(), 1)
        delay_ms = max(1, round(delta * 1000 / speed))
        if delta > self._GAP_THRESHOLD_S:
            delay_ms = min(delay_ms, self._MAX_GAP_WAIT_MS)
        self._play_callback = self._schedule(delay_ms, self._play_next)

    def _play_next(self):
        self._play_callback = None
        if not self._playing:
            return
        self._select(self._index + 1)
        if self._index == len(self._samples) - 1:
            self._pause()
        else:
            self._schedule_next_sample()

    def destroy(self):
        """Cancel UI work without blocking Tk while the read worker finishes."""
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        self._playing = False
        for callback_id in tuple(self._callbacks):
            self._cancel(callback_id)
        self._loaded_rows = []
        self._samples.clear()
        super().destroy()
