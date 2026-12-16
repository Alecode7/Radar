"""Read-only monitoring UI: coordinates are measured, never inferred from BED."""
from __future__ import annotations

from collections import Counter, deque
from datetime import datetime
import json
import math
from pathlib import Path
import time
import tkinter as tk
from tkinter import messagebox, ttk

try:
    from .target_position import ReferenceZone, range_hint_from_status
    from .vital_display import breath_smoother, heart_smoother
except ImportError:
    from target_position import ReferenceZone, range_hint_from_status
    from vital_display import breath_smoother, heart_smoother

STATE_LABELS = {0: "未识别在床", 1: "在床活动", 2: "在床安静", 3: "疑似入睡"}
COLORS = {"text": "#172b3a", "muted": "#536678", "teal": "#087f8c", "blue": "#2865b0",
          "warn": "#a24b16", "line": "#d4dfe8", "surface": "#ffffff", "pale": "#edf5f7"}


class MonitorDashboard(ttk.Frame):
    def __init__(self, master, *, actions=None, preferences_path=None, replay=False):
        super().__init__(master)
        self.actions = actions or {}
        self.preferences_path = Path(preferences_path) if preferences_path else None
        self.replay = replay
        self.zone = ReferenceZone()
        self.status = None
        self.status_timestamp = None
        self.target = None
        self.mount_config = None
        self._mount_pending = False
        self._mount_action_widgets = []
        self._clock = time.time
        self._connected = False
        self._monitoring = False
        self._heart_rate = 0
        self._heart_age = None
        self._breath_display = breath_smoother()
        self._heart_display = heart_smoother()
        self.stable_display_var = tk.BooleanVar(value=not replay)
        self.stable_note = tk.StringVar(value="")
        self._display_heart_raw = None
        self._device_heart_overlay = None
        self._summary = {}
        self._history = deque(maxlen=30000)
        self._buckets = {}
        self._settings = {"height_above_bed_m": "", "height_m": "1.20", "bed_height_m": "", "horizontal_m": "",
                          "pitch_deg": "", "mount": "床头", "bin_size_cm": "8"}
        self._load_settings()
        self.values = {key: tk.StringVar(value="--") for key in ["bed", "breath", "rate", "heart",
            "quality", "firmware", "position", "position_source", "range", "install", "applied", "night", "coverage", "recording"]}
        self.values["quality"].set("离线回放 · 不连接设备" if replay else "未连接 · 等待设备数据")
        self.values["firmware"].set("固件标识：等待启动日志")
        self.values["position"].set("等待真实坐标")
        self.values["position_source"].set("仅有状态或距离，无法确定左右位置")
        self.values["range"].set("等待有效距离单元")
        self.values["applied"].set("设备安装参数：未读取，尚未确认应用")
        self.values["night"].set("尚未开始记录")
        self.values["coverage"].set("在床识别 -- · 呼吸有效 -- · 心率有效 --")
        self.values["recording"].set("连接后开始测试，将连续保存整次监测")
        self.view_var = tk.StringVar(value="俯视 X/Y")
        self._build()
        self._update_install_label()

    def _invoke(self, key):
        callback = self.actions.get(key)
        if callback:
            callback()

    def _build(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        shell = tk.Canvas(self, background="#f1f5f8", highlightthickness=0)
        shell.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(self, command=shell.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        shell.configure(yscrollcommand=scrollbar.set)
        body = ttk.Frame(shell, padding=12)
        self.body = body
        win = shell.create_window(0, 0, window=body, anchor="nw")
        shell.bind("<Configure>", lambda e: shell.itemconfigure(win, width=e.width))
        body.bind("<Configure>", lambda e: shell.configure(scrollregion=shell.bbox("all")))
        shell.bind("<MouseWheel>", lambda e: shell.yview_scroll(int(-e.delta / 120), "units"))
        body.grid_columnconfigure(0, weight=1)

        banner = ttk.Frame(body, style="Panel.TFrame", padding=12)
        banner.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        banner.grid_columnconfigure(0, weight=1)
        ttk.Label(banner, textvariable=self.values["quality"], style="DashboardHeading.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(banner, textvariable=self.values["firmware"], style="DashboardMuted.TLabel").grid(row=1, column=0, sticky="w", pady=(4, 0))
        tools = ttk.Frame(banner, style="Panel.TFrame")
        tools.grid(row=2, column=0, sticky="w", pady=(10, 0))
        for i, (label, key) in enumerate([("回放日志", "replay"), ("监测报告", "report"), ("打开日志目录", "folder"), ("安装信息", "settings")]):
            callback = self.edit_settings if key == "settings" else lambda k=key: self._invoke(k)
            button = ttk.Button(tools, text=label, command=callback)
            button.grid(row=0, column=i, padx=(0, 8))
            if self.replay and key in {"report", "folder"}:
                button.state(["disabled"])

        cards = ttk.Frame(body)
        cards.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        for i, (label, key, accent) in enumerate([("设备判断 · 在床", "bed", "#087f8c"),
                ("呼吸信号", "breath", "#2865b0"), ("有效呼吸率 / 分", "rate", "#087f8c"),
                ("心率估计 / 分", "heart", "#a24b16")]):
            cards.grid_columnconfigure(i, weight=1, uniform="overview")
            panel = ttk.Frame(cards, style="Panel.TFrame", padding=10)
            panel.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 4, 0 if i == 3 else 4))
            tk.Frame(panel, height=3, background=accent).pack(fill="x", pady=(0, 7))
            ttk.Label(panel, text=label, style="DashboardMuted.TLabel").pack(anchor="w")
            ttk.Label(panel, textvariable=self.values[key], style="DashboardValue.TLabel").pack(anchor="w", pady=(4, 0))

        if not self.replay:
            display_controls = ttk.Frame(cards)
            display_controls.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(8, 0))
            display_controls.grid_columnconfigure(0, weight=1)
            self.stable_toggle = ttk.Checkbutton(display_controls, text="平稳显示（实验，可随时关闭）",
                variable=self.stable_display_var, command=self._toggle_stable_display)
            self.stable_toggle.grid(row=0, column=0, sticky="w")
            note = ttk.Label(display_controls, textvariable=self.stable_note,
                style="DashboardMuted.TLabel", justify="left", wraplength=600)
            note.grid(row=1, column=0, sticky="ew", pady=(3, 0))
            display_controls.bind("<Configure>",
                lambda e: note.configure(wraplength=max(220, e.width - 8)))

        spatial = ttk.Frame(body, style="Panel.TFrame", padding=12)
        spatial.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        spatial.grid_columnconfigure(0, weight=3)
        spatial.grid_columnconfigure(1, weight=2)
        heading = ttk.Frame(spatial, style="Panel.TFrame")
        heading.grid(row=0, column=0, columnspan=2, sticky="ew")
        heading.grid_columnconfigure(0, weight=1)
        ttk.Label(heading, text="目标位置与检测区域", style="DashboardHeading.TLabel").grid(row=0, column=0, sticky="w")
        select = ttk.Combobox(heading, textvariable=self.view_var, values=("俯视 X/Y", "侧视 Y/Z"), width=12, state="readonly")
        select.grid(row=0, column=1, sticky="e")
        select.bind("<<ComboboxSelected>>", lambda e: self.draw_position())
        self.position_canvas = tk.Canvas(spatial, height=330, background="#ffffff", highlightthickness=0)
        self.position_canvas.grid(row=1, column=0, sticky="nsew", pady=(8, 0), padx=(0, 14))
        self.position_canvas.bind("<Configure>", lambda e: self.draw_position())
        info = ttk.Frame(spatial, style="Panel.TFrame")
        info.grid(row=1, column=1, sticky="nsew", pady=(12, 0))
        info.grid_columnconfigure(0, weight=1)
        for row, (key, style) in enumerate([("position", "DashboardHeading.TLabel"),
                ("position_source", "DashboardMuted.TLabel"), ("applied", "Panel.TLabel"),
                ("range", "Panel.TLabel"), ("install", "DashboardMuted.TLabel")]):
            label = ttk.Label(info, textvariable=self.values[key], style=style, wraplength=270, justify="left")
            label.grid(row=row, column=0, sticky="nw", pady=(0, 12))
            info.bind("<Configure>", lambda e, w=label: w.configure(wraplength=max(e.width-12, 140)), add="+")
        self.coordinate_note = tk.StringVar(value="虚线框：默认检测区域参考，未读回。\n原始坐标以雷达为参考。\n仅保存不会改变检测，应用需雷达回传确认。")
        ttk.Label(info, textvariable=self.coordinate_note,
                  style="DashboardMuted.TLabel", wraplength=270).grid(row=5, column=0, sticky="nw")

        night = ttk.Frame(body, style="Panel.TFrame", padding=12)
        night.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        night.grid_columnconfigure(0, weight=1)
        ttk.Label(night, text="整次监测 · 不因短暂离床清零", style="DashboardHeading.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(night, textvariable=self.values["night"], style="Panel.TLabel").grid(row=1, column=0, sticky="w", pady=(5, 2))
        ttk.Label(night, textvariable=self.values["coverage"], style="DashboardMuted.TLabel").grid(row=2, column=0, sticky="w")
        self.timeline = tk.Canvas(night, height=86, background="#ffffff", highlightthickness=0)
        self.timeline.grid(row=3, column=0, sticky="ew", pady=(4, 4))
        self.timeline.bind("<Configure>", lambda e: self.draw_timeline())
        ttk.Label(night, textvariable=self.values["recording"], style="DashboardMuted.TLabel", wraplength=800).grid(row=4, column=0, sticky="w")

        detail = ttk.Frame(body, style="Panel.TFrame", padding=12)
        detail.grid(row=4, column=0, sticky="ew")
        detail.grid_columnconfigure(0, weight=1)
        ttk.Label(detail, text="每5分钟观察 · 全部样本参与，状态为设备判断", style="DashboardHeading.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 8))
        columns = ("time", "state", "samples", "bed", "br", "hr")
        self.table = ttk.Treeview(detail, columns=columns, show="headings", height=5, selectmode="browse")
        for name, text, width in zip(columns, ("时间", "主要状态", "样本", "在床占比", "有效呼吸均值", "有效心率均值"), (100, 115, 65, 85, 120, 120)):
            self.table.heading(name, text=text)
            self.table.column(name, width=width, minwidth=50, stretch=True, anchor="center")
        self.table.grid(row=1, column=0, sticky="ew")
        scroll = ttk.Scrollbar(detail, command=self.table.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.table.configure(yscrollcommand=scroll.set)
        marking = ttk.Frame(detail, style="Panel.TFrame")
        marking.grid(row=2, column=0, sticky="w", pady=(8, 0))
        ttk.Label(marking, text="现场标记", style="Panel.TLabel").grid(row=0, column=0, padx=(0, 8))
        for i, label in enumerate(("实际在床", "实际离床", "翻身", "空床"), 1):
            button = ttk.Button(marking, text=label, command=lambda text=label: self.actions.get("mark", lambda x: None)(text))
            button.grid(row=0, column=i, padx=(0, 6))
            if self.replay:
                button.state(["disabled"])

    def reset_recording(self):
        self.reset_display_filters()
        self.status = None
        self.status_timestamp = None
        self.target = None
        self._history.clear()
        self._buckets.clear()
        self.table.delete(*self.table.get_children())
        self._summary = {}
        for key in ("bed", "breath", "rate", "heart"):
            self.values[key].set("--")
        self.draw_position()
        self.draw_timeline()

    def update_status(self, status, timestamp, *, heart_rate=0, heart_age_s=None, redraw=True):
        if not self.replay:
            if self.status_timestamp is not None and timestamp - self.status_timestamp > 5:
                self.reset_display_filters()
            if not status.in_bed or status.is_active:
                self.reset_display_filters()
            else:
                self._breath_display.observe(status.breath_rate if status.breath_valid else None, timestamp)
        self.status, self.status_timestamp = status, timestamp
        self._heart_rate, self._heart_age = heart_rate, heart_age_s
        self._history.append((timestamp, status.sleep_state, status.in_bed))
        bucket = int(timestamp // 300) * 300
        stats = self._buckets.setdefault(bucket, {"states": Counter(), "n": 0, "bed": 0, "br": [], "hr": []})
        stats["n"] += 1
        stats["states"][status.sleep_state] += 1
        stats["bed"] += int(status.in_bed)
        if status.in_bed and status.breath_valid and status.breath_rate > 0:
            stats["br"].append(status.breath_rate)
        if status.in_bed and heart_rate > 0 and heart_age_s is not None and 0 <= heart_age_s <= 10:
            stats["hr"].append(heart_rate)
        if redraw:
            self.refresh_values(timestamp if self.replay else None)
            self.draw_position()
            self.draw_timeline()
            self.refresh_table(bucket)

    def refresh_table(self, bucket=None):
        for key in ([bucket] if bucket is not None else sorted(self._buckets)):
            stats = self._buckets[key]
            def mean(values):
                return f"{sum(values)/len(values):.1f}" if values else "--"
            values = (datetime.fromtimestamp(key).strftime("%m-%d %H:%M"),
                      STATE_LABELS.get(stats["states"].most_common(1)[0][0], "未知"), stats["n"],
                      f"{stats['bed']/stats['n']:.0%}", mean(stats["br"]), mean(stats["hr"]))
            iid = str(key)
            if self.table.exists(iid):
                self.table.item(iid, values=values)
            else:
                self.table.insert("", "end", iid=iid, values=values)
        if not self.replay and self.table.get_children():
            self.table.see(self.table.get_children()[-1])

    def set_target(self, target):
        self.target = target
        self.draw_position()

    def set_firmware(self, text):
        self.values["firmware"].set(f"固件标识：{text}")

    def tick(self, *, connected, monitoring, summary=None, csv_path=None):
        if not self.replay and (not connected or not monitoring):
            self.reset_display_filters()
        self._connected, self._monitoring = connected, monitoring
        if summary is not None:
            self._summary = summary
        self.refresh_values()
        if csv_path:
            self.values["recording"].set(f"连续记录：{Path(csv_path).name}（全部状态均保存）")
        self.draw_position()

    def refresh_values(self, now=None):
        now = self._clock() if now is None else now
        age = max(now-self.status_timestamp, 0) if self.status_timestamp is not None else None
        fresh = self.status is not None and (self.replay or (self._connected and self._monitoring and age <= 5))
        if not self.replay:
            if not self._connected:
                quality = "串口未连接 · 历史值不代表当前状态"
            elif not self._monitoring:
                quality = "监测已停止 · 等待开始测试"
            elif age is None:
                quality = "已连接 · 等待状态数据"
            elif age > 10:
                quality = f"数据中断 {age:.0f}秒 · 当前状态未知"
            elif age > 5:
                quality = f"数据延迟 {age:.0f}秒 · 等待新数据"
            else:
                quality = f"正在收数 · 最近状态 {age:.1f}秒前"
            self.values["quality"].set(quality)
        if fresh:
            s = self.status
            self.values["bed"].set("在床" if s.in_bed else "未识别在床")
            self.values["breath"].set("有效" if s.breath_valid else "待稳定 / 无效")
            self.values["rate"].set(str(s.breath_rate) if s.in_bed and s.breath_valid and s.breath_rate>0 else "--")
            valid_hr = s.in_bed and self._heart_rate>0 and self._heart_age is not None and 0<=self._heart_age+(now-self.status_timestamp)<=10
            self.values["heart"].set(str(self._heart_rate) if valid_hr else "--")
        else:
            for key in ("bed", "breath", "rate", "heart"):
                self.values[key].set("未知" if self.status else "--")
        if not self.replay:
            self._refresh_display_overlay(now, fresh)
            overlay = self.__dict__.get("_device_heart_overlay")
            if overlay is not None and fresh and self.status.in_bed:
                bpm, age_s, kind, held, at = overlay
                held = held or age_s+max(0.,now-at)>10 or self.status.is_active
                suffix = "（保持）" if held else "（候选）" if kind==2 else ""
                self.values["heart"].set(f"{bpm}{suffix}")
        n = self._summary.get("count", 0)
        if n:
            def pct(key):
                return f"{self._summary.get(key, 0)/n:.1%}"
            first, last = self._summary.get("first"), self._summary.get("last")
            span = f"{datetime.fromtimestamp(first):%m-%d %H:%M} — {datetime.fromtimestamp(last):%m-%d %H:%M}" if first is not None and last is not None else ""
            self.values["night"].set(f"{span}  |  {n:,}条状态  |  中断{self._summary.get('gaps_gt10', 0)}次")
            self.values["coverage"].set(f"在床识别 {pct('bed_samples')} · 呼吸有效 {pct('breath_valid_samples')} · 心率有效 {pct('hr_samples')}（按状态样本）")

    def reset_display_filters(self):
        self._breath_display.reset()
        self._heart_display.reset()
        self._display_heart_raw = None
        self._device_heart_overlay = None

    def update_device_heart_value(self, bpm, age_s, kind, held, timestamp):
        """Device-only display overlay; never touches history/report buckets."""
        self._device_heart_overlay = None if bpm is None else (bpm,age_s,kind,held,timestamp)
        if bpm is None:
            self._heart_rate=0
            self._heart_age=None
            self._heart_display.reset()
        self.refresh_values()

    def update_heart_display(self, bpm, timestamp, *, fresh=True, confirmed_timestamp=None):
        """Observe an estimator event without changing raw history or buckets."""
        allowed = (self.status is not None and self.status_timestamp is not None
                   and 0 <= timestamp - self.status_timestamp <= 5
                   and self.status.in_bed and not self.status.is_active)
        if allowed:
            self._display_heart_raw = bpm
            self._heart_display.observe(bpm, timestamp if confirmed_timestamp is None else confirmed_timestamp, fresh=fresh)
        else:
            self._heart_display.reset()
            self._display_heart_raw = None
        self.refresh_values()

    def _toggle_stable_display(self):
        # Filters observe live data even when off; switching never alters data.
        self.refresh_values()

    def _refresh_display_overlay(self, now, fresh):
        br = self._breath_display.value(now)
        hr = self._heart_display.value(now)
        if not self.stable_display_var.get():
            self.stable_note.set("已关闭：恢复原数值显示。原始日志与报告统计始终不变。")
            return
        s = self.status
        usable = fresh and s.in_bed and not s.is_active
        if fresh:
            self.values["rate"].set(str(br) if usable and s.breath_valid and br is not None else "--")
            self.values["heart"].set(str(hr) if usable and hr is not None else "--")
        raw_br = str(s.breath_rate) if fresh and s.in_bed and s.breath_valid and s.breath_rate > 0 else "--"
        raw_hr = str(self._display_heart_raw) if usable and hr is not None and self._display_heart_raw else "--"
        if not fresh:
            state = "等待新数据"
        elif not s.in_bed:
            state = "未识别在床，清空显示"
        elif s.is_active:
            state = "动作干扰，等待安静数据"
        else:
            state = f"呼吸：{self._breath_display.state}；心率：{self._heart_display.state}"
        self.stable_note.set(f"仅平稳本页数值；原始值 呼吸 {raw_br} / 心率估计 {raw_hr}。\n"
            f"{state}。日志、趋势和报告保留原值；平稳显示会增加跟随延迟。")

    def draw_position(self):
        if not hasattr(self, "position_canvas"):
            return
        canvas = self.position_canvas
        canvas.delete("all")
        w, h = max(canvas.winfo_width(), 320), max(canvas.winfo_height(), 270)
        left, right, top, bottom = 44, w-20, 30, h-40
        side = self.view_var.get() == "侧视 Y/Z"
        bed_frame = self.mount_config is not None and self.mount_config.enabled
        if side:
            bounds = (min(0, self.zone.y_min-20), max(250, self.zone.y_max+20), min(-120, self.zone.z_min-20),
                      max(120, self.mount_config.height_cm+20 if bed_frame else 120, self.zone.z_max+20))
            zone = (self.zone.y_min, self.zone.y_max, self.zone.z_min, self.zone.z_max)
            axis_x, axis_y = "床面前方 Y / cm" if bed_frame else "前方 Y / cm", "距床面 Z / cm" if bed_frame else "Z / cm"
        else:
            bounds = (min(-125, self.zone.x_min-20), max(125, self.zone.x_max+20), min(0, self.zone.y_min-20), max(250, self.zone.y_max+20))
            zone = (self.zone.x_min, self.zone.x_max, self.zone.y_min, self.zone.y_max)
            axis_x, axis_y = "左右 X / cm", "床面前方 Y / cm" if bed_frame else "前方 Y / cm"
        xmin, xmax, ymin, ymax = bounds
        scale = min((right-left)/(xmax-xmin), (bottom-top)/(ymax-ymin))
        px = lambda x: (left+right)/2 + (x-(xmin+xmax)/2)*scale
        py = lambda y: (top+bottom)/2 - (y-(ymin+ymax)/2)*scale
        for x in range(math.ceil(xmin/50)*50, xmax+1, 50):
            canvas.create_line(px(x), py(ymin), px(x), py(ymax), fill="#edf1f5")
            canvas.create_text(px(x), py(ymin)+13, text=str(x), fill=COLORS["muted"], font=("Consolas", 8))
        for y in range(math.ceil(ymin/50)*50, ymax+1, 50):
            canvas.create_line(px(xmin), py(y), px(xmax), py(y), fill="#edf1f5")
            canvas.create_text(px(xmin)-5, py(y), text=str(y), anchor="e", fill=COLORS["muted"], font=("Consolas", 8))
        canvas.create_rectangle(px(zone[0]), py(zone[3]), px(zone[1]), py(zone[2]), fill="#eff8f8", outline=COLORS["teal"], dash=(5,3), width=1.5)
        canvas.create_text(px((zone[0]+zone[1])/2), py(zone[3])+12, text="设备检测框" if self.mount_config else "检测区域参考", fill=COLORS["teal"], font=("Microsoft YaHei UI",9))
        radar_z = self.mount_config.height_cm if side and bed_frame else 0
        canvas.create_oval(px(0)-5, py(radar_z)-5, px(0)+5, py(radar_z)+5, fill=COLORS["text"], outline="")
        canvas.create_text(px(0)+10, py(radar_z), text="雷达", anchor="w", fill=COLORS["text"], font=("Microsoft YaHei UI",9))
        if side and bed_frame:
            canvas.create_line(px(xmin), py(0), px(xmax), py(0), fill="#a24b16", width=2, tags="bed_reference")
            canvas.create_text(px(xmax), py(0)-8, text="床面 Z=0", anchor="e", fill="#a24b16", font=("Microsoft YaHei UI",9), tags="bed_reference")
        canvas.create_text((left+right)/2, h-8, text=axis_x, fill=COLORS["muted"], font=("Microsoft YaHei UI",9))
        canvas.create_text(left-20, 10, text=axis_y, anchor="w", fill=COLORS["muted"], font=("Microsoft YaHei UI",9))
        now = self.status_timestamp if self.replay and self.status_timestamp is not None else self._clock()
        fresh_target = self.target is not None and 0<=now-self.target.timestamp<=3 and (self.replay or (self._connected and self._monitoring))
        if fresh_target:
            p = self.mount_config.transform_position(self.target) if bed_frame else self.target
            x, y = (p.y_cm,p.z_cm) if side else (p.x_cm,p.y_cm)
            inside_view = xmin<=x<=xmax and ymin<=y<=ymax
            inside_zone = self.zone.contains(p)
            color = COLORS["teal"] if inside_zone else COLORS["warn"]
            if inside_view:
                canvas.create_oval(px(x)-10,py(y)-10,px(x)+10,py(y)+10,outline=color,width=2)
                canvas.create_oval(px(x)-4,py(y)-4,px(x)+4,py(y)+4,fill=color,outline="")
            self.values["position"].set(f"X {p.x_cm/100:+.2f}m  Y {p.y_cm/100:.2f}m\nZ {p.z_cm/100:+.2f}m · {'框内' if inside_zone else '框外'}" + (" · 视图外" if not inside_view else ""))
            self.values["position_source"].set(f"来源：{p.source} · {p.count}个反射点\n候选反射位置，不等于已确认人体轨迹")
        else:
            self.values["position"].set("位置已过期" if self.target else "等待真实坐标")
            self.values["position_source"].set("当前未收到新鲜X/Y/Z；不会用在床状态生成位置点")
        hint = None
        if self.status is not None and self.status_timestamp is not None and 0<=now-self.status_timestamp<=5:
            try:
                hint = range_hint_from_status(self.status, float(self._settings["bin_size_cm"]))
            except (ValueError, TypeError):
                pass
        self.values["range"].set(f"雷达斜距线索 ≈ {hint:.2f}m\n按{self._settings['bin_size_cm']}cm/单元换算，仅参考；未读回设备分辨率" if hint is not None else "距离线索：暂无有效值\n只有距离不能确定左右或高度")

    def draw_timeline(self):
        if not hasattr(self, "timeline"):
            return
        c = self.timeline
        c.delete("all")
        width = max(c.winfo_width(), 300)
        if len(self._history)<2:
            c.create_text(16,32,anchor="w",text="等待数据；中断区间留空，不计作离床",fill=COLORS["muted"],font=("Microsoft YaHei UI",9))
            return
        rows=list(self._history)
        start,end=rows[0][0],rows[-1][0]
        scale=(width-28)/max(end-start,1)
        palette={0:"#b7c3ce",1:"#dc9a52",2:"#34999b",3:"#7668a9"}
        # At most one rectangle per display pixel; gaps remain white.
        spans=[]
        for a,b in zip(rows,rows[1:]):
            if b[0]-a[0]>5:
                continue
            x1,x2=int(14+(a[0]-start)*scale),int(14+(b[0]-start)*scale)
            if spans and spans[-1][2]==a[1] and x1<=spans[-1][1]+1:
                spans[-1]=(spans[-1][0],x2,a[1])
            else:
                spans.append((x1,x2,a[1]))
        for x1,x2,state in spans:
            c.create_rectangle(x1,18,max(x2,x1+1),38,fill=palette.get(state,"#b7c3ce"),outline="")
        c.create_text(14,51,anchor="w",text=datetime.fromtimestamp(start).strftime("%m-%d %H:%M"),fill=COLORS["muted"],font=("Consolas",9))
        c.create_text(width-14,51,anchor="e",text=datetime.fromtimestamp(end).strftime("%m-%d %H:%M"),fill=COLORS["muted"],font=("Consolas",9))
        c.create_text(14,75,anchor="w",text="灰：未识别在床   橙：活动   青：安静   紫：疑似入睡   空白：无数据",fill=COLORS["muted"],font=("Microsoft YaHei UI",8))

    def _load_settings(self):
        if self.preferences_path and self.preferences_path.exists():
            try:
                data=json.loads(self.preferences_path.read_text(encoding="utf-8"))
                self._settings.update({k:str(v) for k,v in data.items() if k in self._settings})
            except (OSError, ValueError, TypeError):
                pass

    def _update_install_label(self):
        s=self._settings
        relative=s.get('height_above_bed_m', '') or '未填'
        self.values["install"].set(f"本地填写：芯片距床面{relative}m · 下倾{s['pitch_deg'] or '未填'}°\n位置：{s['mount']} · 水平距胸口{s['horizontal_m'] or '未填'}m\n离地记录：雷达{s['height_m'] or '未填'}m / 床面{s['bed_height_m'] or '未填'}m")

    def set_mount_pending(self, pending, text=None):
        self._mount_pending = pending
        self._mount_action_widgets = [w for w in self._mount_action_widgets if w.winfo_exists()]
        for widget in self._mount_action_widgets:
            widget.state(["disabled"] if pending or self.replay else ["!disabled"])
        if text:
            self.values["applied"].set(text)

    def set_device_config(self, config, text=None):
        self.mount_config = config
        self.target = None
        if config is None:
            self.zone = ReferenceZone()
            self.coordinate_note.set("虚线框：默认参考，尚未读回。\n原始坐标以雷达为参考。\n应用须收到设备参数回传确认。")
            label = "设备安装参数：未读取，尚未确认应用"
        else:
            self.zone = ReferenceZone(config.x_min,config.x_max,config.y_min,config.y_max,config.z_min,config.z_max)
            if config.enabled:
                label=f"雷达已确认：距床面{config.height_cm/100:.2f}m · 下倾{config.pitch_deg}°\n检测使用床面坐标；Z=0为床垫表面"
                try:
                    try:
                        from .mount_config import mount_values_from_settings
                    except ImportError:
                        from mount_config import mount_values_from_settings
                    if mount_values_from_settings(self._settings) != (config.height_cm, config.pitch_deg):
                        label += "\n本地另有修改，尚未同步"
                except ValueError:
                    label += "\n本地安装信息尚未填写完整"
                self.coordinate_note.set("虚线框来自设备回传。\n位置按已确认的高度、倾角换算。\n床面坐标：Z=0为床面，向上为正。")
            else:
                label="雷达已确认：高度补偿未启用（原始检测范围）"
                self.coordinate_note.set("虚线框来自设备回传。\n高度补偿未启用，使用原始坐标。\n本地填写值不会自动写入设备。")
        self.values["applied"].set(text or label)
        self.draw_position()

    def save_installation_settings(self, values, *, apply=False):
        proposed={key:str(values.get(key, self._settings.get(key, ""))).strip() for key in self._settings}
        for key in ("height_above_bed_m","height_m","bed_height_m","horizontal_m","pitch_deg","bin_size_cm"):
            if proposed[key]:
                n=float(proposed[key])
                limit=80 if key=="pitch_deg" else (100 if key=="bin_size_cm" else (3 if key=="height_above_bed_m" else 20))
                if not math.isfinite(n) or n<0 or n>limit or (key=="bin_size_cm" and n==0):
                    raise ValueError("芯片距床面高度需为0—3m，向下倾角需为0—80°；各项均需为有限数值。")
        if not proposed["bin_size_cm"]:
            raise ValueError("请填写参考距离单元间距，当前工程参考值为8cm。")
        if apply:
            try:
                from .mount_config import mount_values_from_settings
            except ImportError:
                from mount_config import mount_values_from_settings
            mount_values_from_settings(proposed)
        if self.preferences_path:
            self.preferences_path.write_text(json.dumps(proposed,ensure_ascii=False,indent=2),encoding="utf-8")
        self._settings=proposed
        self._update_install_label()
        self.draw_position()
        callback=self.actions.get("settings_saved")
        if callback:
            callback(dict(proposed))
        self.values["applied"].set("本地已保存，尚未同步；设备仍使用上次确认的参数。" if self.mount_config is not None else "本地已保存，尚未下发；点击“保存并应用到雷达”生效。")
        if apply:
            action=self.actions.get("apply_mount")
            return bool(action and action(dict(proposed)))
        return True

    def edit_settings(self):
        dialog=tk.Toplevel(self)
        dialog.title("安装高度与实际检测范围")
        dialog.resizable(False,False)
        dialog.transient(self.winfo_toplevel())
        fields={}
        field_specs=[("height_above_bed_m","芯片距床垫表面（垂直）/ m"),("pitch_deg","向下倾斜角（相对水平）/ °"),
                ("mount","安装位置（记录）"),("height_m","雷达离地高度（可选）/ m"),
                ("bed_height_m","床面离地高度（可选）/ m"),("horizontal_m","至胸口水平距离（记录）/ m"),
                ("bin_size_cm","参考距离单元间距 / cm")]
        for row,(key,label) in enumerate(field_specs):
            ttk.Label(dialog,text=label).grid(row=row,column=0,sticky="w",padx=16,pady=8)
            var=tk.StringVar(value=self._settings[key]);fields[key]=var
            ttk.Entry(dialog,textvariable=var,width=22).grid(row=row,column=1,padx=16,pady=8)
        ttk.Label(dialog,text="例如芯片高于床垫60cm，填0.60；不是离地高度。\n应用会先停止测试，设备回传确认后才调整检测。\n仅保存不会下发；设备重启后需重新应用。",wraplength=440).grid(row=7,column=0,columnspan=2,padx=16,pady=10)
        ttk.Label(dialog,textvariable=self.values["applied"],wraplength=440).grid(row=8,column=0,columnspan=2,padx=16,pady=8)
        def save(apply=False):
            proposed={k:v.get().strip() for k,v in fields.items()}
            try:
                self.save_installation_settings(proposed, apply=apply)
            except (ValueError,OSError) as exc:
                messagebox.showerror("保存安装信息",str(exc),parent=dialog);return
        actions=ttk.Frame(dialog)
        actions.grid(row=9,column=0,columnspan=2,padx=12,pady=(4,8))
        ttk.Button(actions,text="仅保存到电脑",command=save).grid(row=0,column=0,padx=4)
        for col,(label,callback) in enumerate([
                ("保存并应用到雷达",lambda: save(True)),
                ("读取雷达参数",lambda: self._invoke("query_mount"))],1):
            button=ttk.Button(actions,text=label,command=callback)
            button.grid(row=0,column=col,padx=4)
            self._mount_action_widgets.append(button)
        bottom=ttk.Frame(dialog)
        bottom.grid(row=10,column=0,columnspan=2,pady=(0,12))
        off=ttk.Button(bottom,text="恢复原始检测范围",command=lambda: self._invoke("disable_mount"))
        off.grid(row=0,column=0,padx=6);self._mount_action_widgets.append(off)
        ttk.Button(bottom,text="关闭",command=dialog.destroy).grid(row=0,column=1,padx=6)
        self.set_mount_pending(self._mount_pending)


def configure_dashboard_style(root):
    style=ttk.Style(root)
    style.configure("DashboardHeading.TLabel",background="#ffffff",foreground=COLORS["text"],font=("Microsoft YaHei UI",11,"bold"))
    style.configure("DashboardMuted.TLabel",background="#ffffff",foreground=COLORS["muted"],font=("Microsoft YaHei UI",9))
    style.configure("DashboardValue.TLabel",background="#ffffff",foreground=COLORS["text"],font=("Microsoft YaHei UI",16,"bold"))
