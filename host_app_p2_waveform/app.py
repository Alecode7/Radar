from __future__ import annotations

from collections import deque
from dataclasses import asdict
from datetime import datetime
import math
import os
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    from .heart_rate import HeartRateEstimator, parse_heart_raw_line
    from .device_heart import parse_device_heart_line, held_device_heart, STATE_NAMES as DEVICE_HEART_STATES
    from .device_display import DisplayStore
    from .phase_waveform import PhaseWaveformProcessor
    from .parsers import HIF_MSG_ID_OBJECTS
    from .parsers import Point, parse_sleep_line
    from .session_export import write_session_csv, write_session_report
    from .session_timing import session_timing, format_seconds
    from .session_metrics import (
        SleepOnsetTracker,
        calculate_heart_session_stats,
        calculate_motion_score,
        calculate_sleep_quality_score,
        calculate_ten_minute_summary,
        evaluate_monitoring_alerts,
        session_duration_notice,
        should_auto_export_session,
        split_vital_segments,
        stream_health_state,
    )
    from .serial_service import SerialDependencyError, SerialEvent, SerialService
    from .spi_service import SpiHifService
    from .stream_decoder import SerialStreamDecoder
    from .monitor_dashboard import MonitorDashboard, configure_dashboard_style
    from .overnight_recorder import OvernightRecorder
    from .target_position import parse_target_line, position_from_points
    from .mount_config import parse_mount_response, mount_values_from_settings
    from .calibration_store import CalibrationFlow
    from .sleep_report import write_monitoring_report
except ImportError:  # Allows `uv run python main.py` from the host_app project root.
    from heart_rate import HeartRateEstimator, parse_heart_raw_line
    from device_heart import parse_device_heart_line, held_device_heart, STATE_NAMES as DEVICE_HEART_STATES
    from device_display import DisplayStore
    from phase_waveform import PhaseWaveformProcessor
    from parsers import HIF_MSG_ID_OBJECTS
    from parsers import Point, parse_sleep_line
    from session_export import write_session_csv, write_session_report
    from session_timing import session_timing, format_seconds
    from session_metrics import (
        SleepOnsetTracker,
        calculate_heart_session_stats,
        calculate_motion_score,
        calculate_sleep_quality_score,
        calculate_ten_minute_summary,
        evaluate_monitoring_alerts,
        session_duration_notice,
        should_auto_export_session,
        split_vital_segments,
        stream_health_state,
    )
    from serial_service import SerialDependencyError, SerialEvent, SerialService
    from spi_service import SpiHifService
    from stream_decoder import SerialStreamDecoder
    from monitor_dashboard import MonitorDashboard, configure_dashboard_style
    from overnight_recorder import OvernightRecorder
    from target_position import parse_target_line, position_from_points
    from mount_config import parse_mount_response, mount_values_from_settings
    from calibration_store import CalibrationFlow
    from sleep_report import write_monitoring_report


DEFAULT_BAUDRATES = ("115200", "460800", "921600", "1000000", "2000000")
HOST_BUILD_MARKER = "MONITOR_HOME_RSP_20261111_V20"
MAX_LOG_LINES = 600
MIN_SESSION_SUMMARY_FRAMES = 150
TEN_MINUTE_FRAMES = 10 * 60 * 5
TREND_WINDOWS = {"5分钟": 5 * 60, "15分钟": 15 * 60, "30分钟": 30 * 60}
PHASE_WINDOWS = {
    "2分钟": 2 * 60,
    "5分钟": 5 * 60,
    "10分钟": 10 * 60,
    "30分钟": 30 * 60,
    "60分钟": 60 * 60,
}
PHASE_ANTENNAS = {"自动": None, "天线0": 0, "天线1": 1, "天线2": 2}
PHASE_REDRAW_INTERVAL_MS = 400
EVENT_DRAIN_BUDGET_S = 0.012
EVENT_DRAIN_MAX_ITEMS = 64
LOG_DIR = Path.home() / "Desktop" / "MRS6130睡眠雷达日志"
DISPLAY_MODE_MOTION = "运动点"
DISPLAY_MODE_SCENE = "场景图"
DISPLAY_MODE_MIXED = "混合图"
DISPLAY_MODES = (DISPLAY_MODE_MOTION, DISPLAY_MODE_SCENE, DISPLAY_MODE_MIXED)
MOTION_POINT_FILL = "#2563eb"
SCENE_POINT_FILL = "#94a3b8"
COMMON_COMMANDS = (
    ("一键开始测试", "mmwc stop\nmmwc report points 100\nmmwc start"),
    ("配置100帧处理", "mmwc report points 100"),
    ("配置连续处理", "mmwc report points 0"),
    ("启动雷达", "mmwc start"),
    ("停止雷达", "mmwc stop"),
    ("关闭上报", "mmwc report disable"),
)


def format_frames(frames: int) -> str:
    total_seconds = max(frames, 0) // 5
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}时{minutes}分{seconds}秒"
    if minutes:
        return f"{minutes}分{seconds}秒"
    return f"{seconds}秒"


def format_frames_short(frames: int) -> str:
    total_seconds = max(frames, 0) // 5
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def format_clock_time(value: datetime | None) -> str:
    return value.strftime("%H:%M:%S") if value is not None else "--"


class HostApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("MRS6130 雷达监测工作台 · 位置 / 整晚记录 / 回放")
        self.geometry("1420x940")
        self.minsize(1060, 720)

        self.control_serial = SerialService()
        self.data_serial = SerialService()
        self.spi_service = SpiHifService()
        self.event_queue: queue.Queue[tuple[str, int, SerialEvent]] = queue.Queue()
        self._input_generation = {"control": 0, "data": 0}
        self.control_decoder = SerialStreamDecoder()
        self.data_decoder = SerialStreamDecoder()
        self.latest_points: list[Point] = []
        self.scene_points: deque[tuple[float, Point]] = deque(maxlen=2500)
        self.sleep_history: deque[tuple[float, int, int, int, int, int, int, int]] = deque(
            maxlen=3600
        )
        self.heart_history: deque[tuple[float, int]] = deque(maxlen=1200)
        self._sleep_history_window_s = 3600.0
        self._last_pointcloud_at = 0.0
        self._pointcloud_hold_s = 0.75
        self._scene_hold_s = 30.0
        self._monotonic = time.monotonic
        self._wall_time = time.time
        self._last_status_in_bed = False
        self._last_status_sleep_state = 0
        self._session_bed_enter_at: datetime | None = None
        self._session_first_sleep_at: datetime | None = None
        self._session_sleep_confirmed_at: datetime | None = None
        self._session_last_sleep_exit_at: datetime | None = None
        self._session_bed_exit_at: datetime | None = None
        self._sleep_onset_tracker = SleepOnsetTracker()
        self.control_log_lines = deque(maxlen=MAX_LOG_LINES)
        self.spi_log_lines = deque(maxlen=MAX_LOG_LINES)
        self._last_data_diag_log_at = 0.0
        self._last_data_diag_bytes = 0
        self._last_spi_diag_log_at = 0.0
        self._last_spi_diag_signature = None
        self._last_session_summary_exit_count = 0
        self._heart_raw_sample_count = 0
        self._latest_breath_rate = 0
        self._session_heart_attempts = 0
        self._session_heart_values: list[int] = []
        self._session_breath_rates: list[int] = []
        self._latest_heart_rate = 0
        self._latest_heart_rate_at: float | None = None
        self._last_ten_minute_report_bucket = 0
        self._last_monitoring_alerts: tuple[str, ...] = ()
        self._session_records: list[dict[str, object]] = []
        self._session_csv_path: Path | None = None
        self._session_report_path: Path | None = None
        self._latest_sleep_status = None
        self._monitoring_active = False
        self._monitoring_started_at: float | None = None
        self._last_radar_data_at: float | None = None
        self._stream_gap_active = False
        self._stream_gap_started_at: float | None = None
        self._stream_gap_counted_for_session = False
        self._session_stream_gap_count = 0
        self._session_stream_gap_seconds = 0.0
        self.heart_rate_estimator = HeartRateEstimator()
        self._device_heart_source = False
        self._device_heart_last_packet = None
        self._device_show_store = None
        self._device_heart_confirm_id = None
        self._device_heart_confirm_epoch = None
        self._device_heart_metadata_path = None
        self._latest_sleep_status_at = None
        self.phase_waveform = PhaseWaveformProcessor()
        self._phase_waveform_dirty = True
        self._phase_view_end_timestamp: float | None = None
        self._phase_history_scale_updating = False
        self.log_dir = LOG_DIR
        self.log_file_path = self.log_dir / f"mrs6130_sleep_{datetime.now():%Y%m%d_%H%M%S}.txt"
        self._log_file = None

        self.night_recorder = OvernightRecorder(self.log_dir)
        self._night_recording = False
        self._latest_night_report = None
        self._report_jobs = {}
        self._report_results = queue.Queue()
        self._report_after_id = None
        self._report_closed = False
        self._firmware_marker = "未捕获启动标识"
        self._installation_info = {}
        self._recording_error = ""
        self._allow_passive_recording = True
        self._device_mount = None
        self._mount_pending = None
        self._mount_request_sequence = int(time.time() * 1000) % 2000000000 + 1
        self._calibration_flow = None
        self._calibration_after_id = None
        self.calibration_status_var = tk.StringVar(value="校准参数需V6/V7/V8；只需保存一次。")

        self.control_port_var = tk.StringVar()
        self.control_baud_var = tk.StringVar(value="115200")
        self.data_port_var = tk.StringVar()
        self.data_baud_var = tk.StringVar(value="921600")
        self.spi_index_var = tk.StringVar(value="0")
        self.spi_clock_var = tk.StringVar(value="3")
        self.display_mode_var = tk.StringVar(value=DISPLAY_MODE_MOTION)
        self.trend_window_var = tk.StringVar(value="30分钟")
        self.vital_trend_summary_var = tk.StringVar(value="HR -- | BR --")
        self.phase_window_var = tk.StringVar(value="5分钟")
        self.phase_antenna_var = tk.StringVar(value="自动")
        self.phase_follow_latest_var = tk.BooleanVar(value=True)
        self.phase_history_position_var = tk.DoubleVar(value=1000.0)
        self.phase_summary_var = tk.StringVar(value="等待在床HRRAW数据")
        self.connection_var = tk.StringVar(value="控制口未连接")
        self.current_time_var = tk.StringVar(value="当前时间 --")
        self.latest_data_time_var = tk.StringVar(value="最新数据 --")
        self.board_var = tk.StringVar(value="BOARD_MRS6130_P1806/P1812")
        self.show_diag_var = tk.BooleanVar(value=False)

        self.status_vars = {
            "person": tk.StringVar(value="--"),
            "active": tk.StringVar(value="--"),
            "bed": tk.StringVar(value="--"),
            "breath": tk.StringVar(value="--"),
            "breath_rate": tk.StringVar(value="--"),
            "sleep_state": tk.StringVar(value="--"),
            "motion": tk.StringVar(value="0"),
            "micro": tk.StringVar(value="0"),
            "active_points": tk.StringVar(value="0"),
            "motion_level": tk.StringVar(value="--"),
            "turn": tk.StringVar(value="--"),
            "session": tk.StringVar(value="--"),
            "state_duration": tk.StringVar(value="--"),
            "state_ratio": tk.StringVar(value="--"),
            "longest_quiet": tk.StringVar(value="--"),
            "sleep_process": tk.StringVar(value="--"),
            "event_times": tk.StringVar(value="--"),
            "streak": tk.StringVar(value="--"),
            "breath_debug": tk.StringVar(value="--"),
            "breath_quality": tk.StringVar(value="--"),
            "breath_period": tk.StringVar(value="--"),
            "breath_candidate": tk.StringVar(value="--"),
            "breath_summary": tk.StringVar(value="--"),
            "heart_rate": tk.StringVar(value="等待安静数据"),
            "heart_summary": tk.StringVar(value="--"),
            "heart_raw": tk.StringVar(value="等待在床数据"),
            "ten_minute_summary": tk.StringVar(value="等待在床数据"),
            "sleep_quality": tk.StringVar(value="等待整晚记录"),
            "session_alert": tk.StringVar(value="--"),
            "data_quality": tk.StringVar(value="未连接"),
            "session_report": tk.StringVar(value="--"),
        }
        self.data_diag_vars = {
            "bytes": tk.StringVar(value="0"),
            "spi": tk.StringVar(value="--"),
            "magic": tk.StringVar(value="0"),
            "packets": tk.StringVar(value="0"),
            "last_msg": tk.StringVar(value="--"),
            "parse": tk.StringVar(value="--"),
            "hex": tk.StringVar(value="--"),
        }

        self._configure_style()
        self._build_layout()
        self._append_log(
            self.control_log_lines,
            self.control_log_text,
            f"日志将在连接设备后保存到: {self.log_dir}",
        )
        self._update_clock()
        self.refresh_ports()
        self.after(40, self._drain_events)
        self.after(PHASE_REDRAW_INTERVAL_MS, self._refresh_phase_waveform_if_needed)

    def _open_session_log_file(self):
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            log_file = self.log_file_path.open("a", encoding="utf-8", buffering=1)
            log_file.write(f"==== MRS6130 sleep radar log {datetime.now():%Y-%m-%d %H:%M:%S} ====\n")
            log_file.write(f"HOST_BUILD={HOST_BUILD_MARKER}\n")
            return log_file
        except OSError:
            return None

    def _close_session_log_file(self, reason: str = "closed") -> None:
        if self._log_file is None:
            return
        try:
            self._log_file.write(
                f"==== {reason} {datetime.now():%Y-%m-%d %H:%M:%S} ====\n"
            )
            self._log_file.close()
        except OSError:
            pass
        finally:
            self._log_file = None

    def _begin_monitoring_log(self) -> None:
        """Start a separate file for each radar monitoring session."""
        self._close_session_log_file("session finished")
        self.log_file_path = self.log_dir / (
            f"mrs6130_sleep_{datetime.now():%Y%m%d_%H%M%S_%f}.txt"
        )

    def _configure_style(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TFrame", background="#f6f7f9")
        style.configure("Panel.TFrame", background="#ffffff", borderwidth=1, relief="solid")
        style.configure("TLabel", background="#f6f7f9", foreground="#1f2933", font=("Microsoft YaHei UI", 10))
        style.configure("Panel.TLabel", background="#ffffff", foreground="#1f2933", font=("Microsoft YaHei UI", 10))
        style.configure("Title.TLabel", background="#f6f7f9", foreground="#101828", font=("Microsoft YaHei UI", 16, "bold"))
        style.configure("CardTitle.TLabel", background="#ffffff", foreground="#667085", font=("Microsoft YaHei UI", 9))
        style.configure("CardValue.TLabel", background="#ffffff", foreground="#101828", font=("Microsoft YaHei UI", 20, "bold"))
        style.configure("TButton", font=("Microsoft YaHei UI", 10), padding=(10, 6))
        style.configure("Accent.TButton", font=("Microsoft YaHei UI", 10, "bold"), padding=(10, 6))
        style.configure("TCombobox", padding=(6, 4))
        configure_dashboard_style(self)

    def _build_layout(self) -> None:
        root = ttk.Frame(self, padding=14)
        root.grid(row=0, column=0, sticky="nsew")
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        root.grid_rowconfigure(2, weight=1)
        root.grid_columnconfigure(1, weight=1)

        header = ttk.Frame(root)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        header.grid_columnconfigure(0, weight=1)
        ttk.Label(header, text="MRS6130 雷达监测工作台", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        header_status = ttk.Frame(header)
        header_status.grid(row=0, column=1, sticky="e")
        ttk.Label(header_status, textvariable=self.connection_var).grid(
            row=0, column=0, columnspan=2, sticky="e"
        )
        ttk.Label(header_status, textvariable=self.current_time_var).grid(
            row=1, column=0, sticky="e", padx=(0, 12)
        )
        ttk.Label(header_status, textvariable=self.latest_data_time_var).grid(
            row=1, column=1, sticky="e"
        )

        controls_shell = ttk.Frame(root, style="Panel.TFrame", padding=0)
        controls_shell.grid(row=1, column=0, rowspan=2, sticky="nsew", padx=(0, 12))
        controls_shell.grid_rowconfigure(0, weight=1)
        controls_shell.grid_columnconfigure(0, weight=1)

        self.controls_canvas = tk.Canvas(
            controls_shell,
            background="#ffffff",
            highlightthickness=0,
            width=310,
        )
        self.controls_canvas.grid(row=0, column=0, sticky="nsew")
        self.controls_scrollbar = ttk.Scrollbar(
            controls_shell,
            orient="vertical",
            command=self.controls_canvas.yview,
        )
        self.controls_scrollbar.grid(row=0, column=1, sticky="ns")
        self.controls_canvas.configure(yscrollcommand=self.controls_scrollbar.set)

        controls = ttk.Frame(self.controls_canvas, style="Panel.TFrame", padding=12)
        self.controls_content = controls
        self.controls_window = self.controls_canvas.create_window((0, 0), window=controls, anchor="nw")
        self.controls_canvas.bind("<Configure>", self._resize_controls_canvas)
        controls.bind("<Configure>", self._update_controls_scrollregion)
        self.controls_canvas.bind("<Enter>", self._bind_controls_mousewheel)
        self.controls_canvas.bind("<Leave>", self._unbind_controls_mousewheel)
        controls.grid_columnconfigure(0, weight=1)

        row = 0
        ttk.Label(controls, text="设备连接", style="Panel.TLabel").grid(row=row, column=0, sticky="w")
        row += 1
        ttk.Label(controls, text="控制/日志口", style="Panel.TLabel").grid(row=row, column=0, sticky="w", pady=(10, 0))
        row += 1
        self.control_port_combo = ttk.Combobox(
            controls, textvariable=self.control_port_var, width=28, state="readonly"
        )
        self.control_port_combo.grid(row=row, column=0, sticky="ew", pady=(8, 4))
        row += 1
        self.control_baud_combo = ttk.Combobox(
            controls, textvariable=self.control_baud_var, width=28, values=DEFAULT_BAUDRATES
        )
        self.control_baud_combo.grid(row=row, column=0, sticky="ew", pady=4)
        row += 1

        button_row = ttk.Frame(controls, style="Panel.TFrame")
        button_row.grid(row=row, column=0, sticky="ew", pady=(8, 12))
        button_row.grid_columnconfigure((0, 1), weight=1)
        ttk.Button(button_row, text="刷新", command=self.refresh_ports).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.one_click_connect_button = ttk.Button(
            button_row,
            text="一键连接",
            style="Accent.TButton",
            command=self.toggle_device_connection,
        )
        self.one_click_connect_button.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        row += 1

        ttk.Separator(controls).grid(row=row, column=0, sticky="ew", pady=8)
        row += 1
        ttk.Label(controls, text="常用命令", style="Panel.TLabel").grid(row=row, column=0, sticky="w")
        row += 1
        common_row = ttk.Frame(controls, style="Panel.TFrame")
        common_row.grid(row=row, column=0, sticky="ew")
        common_row.grid_columnconfigure((0, 1), weight=1, uniform="command")
        self._control_command_buttons = []
        positions = ((0, 0, 2), (1, 0, 1), (1, 1, 1), (2, 0, 1), (2, 1, 1), (3, 0, 2))
        for (label, command), (r, column, span) in zip(COMMON_COMMANDS, positions, strict=True):
            button = ttk.Button(common_row, text=label, command=lambda c=command: self.send_command(c))
            padx = 0 if span == 2 else ((0, 3) if column == 0 else (3, 0))
            button.grid(row=r, column=column, columnspan=span, sticky="ew", pady=3, padx=padx)
            self._control_command_buttons.append(button)
        row += 1

        calibration_row = ttk.Frame(controls, style="Panel.TFrame")
        calibration_row.grid(row=row, column=0, sticky="ew", pady=(6, 3))
        calibration_row.grid_columnconfigure((0, 1), weight=1)
        self.calibration_save_button = ttk.Button(
            calibration_row, text="一键永久保存", state="disabled",
            command=lambda: self._begin_calibration_operation(save=True),
        )
        self.calibration_save_button.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.calibration_verify_button = ttk.Button(
            calibration_row, text="校验保存结果", state="disabled",
            command=lambda: self._begin_calibration_operation(save=False),
        )
        self.calibration_verify_button.grid(row=0, column=1, sticky="ew", padx=(3, 0))
        row += 1
        ttk.Label(controls, textvariable=self.calibration_status_var, style="Panel.TLabel",
                  wraplength=225, justify="left").grid(row=row, column=0, sticky="ew", pady=(0, 4))
        row += 1

        ttk.Separator(controls).grid(row=row, column=0, sticky="ew", pady=8)
        row += 1
        ttk.Label(controls, text="手动命令", style="Panel.TLabel").grid(row=row, column=0, sticky="w")
        row += 1
        self.command_entry = ttk.Entry(controls)
        self.command_entry.grid(row=row, column=0, sticky="ew", pady=(8, 4))
        self.command_entry.bind("<Return>", lambda _event: self.send_manual_command())
        row += 1
        ttk.Button(controls, text="发送", command=self.send_manual_command).grid(row=row, column=0, sticky="ew")
        row += 1

        ttk.Separator(controls).grid(row=row, column=0, sticky="ew", pady=8)
        row += 1
        ttk.Label(controls, text="板型", style="Panel.TLabel").grid(row=row, column=0, sticky="w")
        row += 1
        ttk.Entry(controls, textvariable=self.board_var).grid(row=row, column=0, sticky="ew", pady=(8, 4))

        workspace = ttk.Notebook(root)
        workspace.grid(row=1, column=1, rowspan=2, sticky="nsew")
        overview = ttk.Frame(workspace)
        overview.grid_rowconfigure(0, weight=1)
        overview.grid_columnconfigure(0, weight=1)
        advanced = ttk.Frame(workspace)
        advanced.grid_rowconfigure(0, weight=1)
        advanced.grid_columnconfigure(0, weight=1)
        workspace.add(overview, text="监测总览与位置")
        workspace.add(advanced, text="详细诊断与波形")
        self.workspace_notebook = workspace
        self.dashboard = MonitorDashboard(overview,
            actions={"replay": self._open_replay, "report": self._open_night_report,
                     "folder": self._open_log_folder, "mark": self._mark_scene,
                     "settings_saved": self._save_installation_metadata,
                     "apply_mount": self._apply_mount_settings,
                     "query_mount": self._query_mount_settings,
                     "disable_mount": self._disable_mount_settings},
            preferences_path=Path(__file__).with_name("monitor_preferences.json"))
        self.dashboard.grid(row=0, column=0, sticky="nsew")
        self._installation_info = dict(self.dashboard._settings)
        content_shell = ttk.Frame(advanced)
        content_shell.grid(row=0, column=0, sticky="nsew")
        content_shell.grid_rowconfigure(0, weight=1)
        content_shell.grid_columnconfigure(0, weight=1)
        self.content_canvas = tk.Canvas(
            content_shell,
            background="#f6f7f9",
            highlightthickness=0,
        )
        self.content_canvas.grid(row=0, column=0, sticky="nsew")
        self.content_scrollbar = ttk.Scrollbar(
            content_shell,
            orient="vertical",
            command=self.content_canvas.yview,
        )
        self.content_scrollbar.grid(row=0, column=1, sticky="ns")
        self.content_canvas.configure(yscrollcommand=self.content_scrollbar.set)

        content = ttk.Frame(self.content_canvas)
        self.content_frame = content
        self.content_window = self.content_canvas.create_window((0, 0), window=content, anchor="nw")
        self.content_canvas.bind("<Configure>", self._resize_content_canvas)
        content.bind("<Configure>", self._update_content_scrollregion)
        self.content_canvas.bind("<Enter>", self._bind_content_mousewheel)
        self.content_canvas.bind("<Leave>", self._unbind_content_mousewheel)
        content.grid_columnconfigure(0, weight=1)
        content.grid_rowconfigure(1, weight=1)

        status = ttk.Frame(content)
        status.grid(row=0, column=0, sticky="ew")
        for col in range(6):
            status.grid_columnconfigure(col, weight=1, uniform="status")
        self._status_card(status, 0, "人员", self.status_vars["person"])
        self._status_card(status, 1, "活动", self.status_vars["active"])
        self._status_card(status, 2, "在床", self.status_vars["bed"])
        self._status_card(status, 3, "呼吸", self.status_vars["breath"])
        self.breath_rate_card = self._status_card(status, 4, "呼吸率", self.status_vars["breath_rate"])
        self._status_card(status, 5, "睡眠", self.status_vars["sleep_state"])

        main = ttk.Frame(content)
        main.grid(row=1, column=0, sticky="nsew", pady=(12, 0))
        main.grid_columnconfigure(0, weight=2)
        main.grid_columnconfigure(1, weight=3)
        main.grid_rowconfigure(0, weight=1)

        side = ttk.Frame(main)
        side.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        side.grid_columnconfigure(0, weight=1)

        metrics = ttk.Frame(side, style="Panel.TFrame", padding=10)
        metrics.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        metrics.grid_columnconfigure(1, weight=1)
        metric_rows = (
            ("运动点 MT/MB", "motion"),
            ("微动点 McT/McB", "micro"),
            ("活动点 Act", "active_points"),
            ("体动指数 0-100", "motion_level"),
            ("翻身/大动作", "turn"),
            ("在床统计", "session"),
            ("状态时长", "state_duration"),
            ("状态占比", "state_ratio"),
            ("最长连续安静", "longest_quiet"),
            ("睡眠过程", "sleep_process"),
            ("关键时间", "event_times"),
            ("十分钟综合", "ten_minute_summary"),
            ("睡眠质量评分", "sleep_quality"),
            ("会话提示", "session_alert"),
            ("数据质量", "data_quality"),
            ("自动报告", "session_report"),
            ("稳定计数", "streak"),
            ("呼吸调试", "breath_debug"),
        )
        for row, (label, key) in enumerate(metric_rows):
            ttk.Label(metrics, text=label, style="Panel.TLabel").grid(row=row, column=0, sticky="w", pady=4)
            ttk.Label(metrics, textvariable=self.status_vars[key], style="Panel.TLabel").grid(
                row=row, column=1, sticky="e", pady=4
            )

        breath_panel = ttk.Frame(side, style="Panel.TFrame", padding=10)
        breath_panel.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        breath_panel.grid_columnconfigure(1, weight=1)
        breath_rows = (
            ("目标/质量", "breath_quality"),
            ("相位/周期", "breath_period"),
            ("候选/稳定", "breath_candidate"),
            ("呼吸统计", "breath_summary"),
            ("候选心率", "heart_rate"),
            ("心率统计", "heart_summary"),
            ("心率原始采样", "heart_raw"),
        )
        for row, (label, key) in enumerate(breath_rows):
            ttk.Label(breath_panel, text=label, style="Panel.TLabel").grid(row=row, column=0, sticky="w", pady=4)
            ttk.Label(breath_panel, textvariable=self.status_vars[key], style="Panel.TLabel").grid(
                row=row, column=1, sticky="e", pady=4
            )

        logs = ttk.Frame(main)
        logs.grid(row=0, column=1, sticky="nsew")
        logs.grid_rowconfigure(2, weight=1)
        logs.grid_columnconfigure(0, weight=1)
        log_actions = ttk.Frame(logs)
        log_actions.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        log_actions.grid_columnconfigure(0, weight=1)
        ttk.Button(log_actions, text="导出CSV", command=self.export_session_csv).grid(
            row=0, column=1, sticky="e", padx=(0, 6)
        )
        ttk.Button(log_actions, text="清空显示", command=self.clear_logs).grid(row=0, column=2, sticky="e")

        trend_notebook = ttk.Notebook(logs)
        self.trend_notebook = trend_notebook
        trend_notebook.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        vital_tab = ttk.Frame(trend_notebook)
        phase_tab = ttk.Frame(trend_notebook)
        self.phase_tab = phase_tab
        trend_notebook.add(vital_tab, text="生命体征趋势")
        trend_notebook.add(phase_tab, text="原始IQ/相位")
        trend_notebook.bind("<<NotebookTabChanged>>", self._on_trend_tab_changed)
        vital_tab.grid_columnconfigure(0, weight=1)
        phase_tab.grid_columnconfigure(0, weight=1)

        trend_panel = ttk.Frame(vital_tab, style="Panel.TFrame", padding=10)
        trend_panel.grid(row=0, column=0, sticky="ew")
        trend_panel.grid_columnconfigure(0, weight=1)
        ttk.Label(trend_panel, text="实时生命体征与状态", style="Panel.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(
            trend_panel,
            textvariable=self.vital_trend_summary_var,
            style="Panel.TLabel",
        ).grid(row=0, column=1, sticky="e", padx=(8, 12))
        trend_window = ttk.Combobox(
            trend_panel,
            textvariable=self.trend_window_var,
            values=tuple(TREND_WINDOWS),
            state="readonly",
            width=7,
        )
        trend_window.grid(row=0, column=2, sticky="e")
        trend_window.bind("<<ComboboxSelected>>", lambda _event: self._draw_sleep_trend())
        self.sleep_trend_canvas = tk.Canvas(
            trend_panel,
            height=360,
            background="#ffffff",
            highlightthickness=0,
        )
        self.sleep_trend_canvas.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.sleep_trend_canvas.bind("<Configure>", lambda _event: self._draw_sleep_trend())

        phase_panel = ttk.Frame(phase_tab, style="Panel.TFrame", padding=10)
        phase_panel.grid(row=0, column=0, sticky="ew")
        phase_panel.grid_columnconfigure(0, weight=1)
        ttk.Label(
            phase_panel,
            textvariable=self.phase_summary_var,
            style="Panel.TLabel",
        ).grid(row=0, column=0, sticky="w")
        phase_antenna = ttk.Combobox(
            phase_panel,
            textvariable=self.phase_antenna_var,
            values=tuple(PHASE_ANTENNAS),
            state="readonly",
            width=7,
        )
        phase_antenna.grid(row=0, column=1, sticky="e", padx=(8, 6))
        phase_antenna.bind("<<ComboboxSelected>>", self._change_phase_antenna)
        ttk.Checkbutton(
            phase_panel,
            text="跟随最新",
            variable=self.phase_follow_latest_var,
            command=self._toggle_phase_follow_latest,
        ).grid(row=0, column=2, sticky="e", padx=(0, 6))
        phase_window = ttk.Combobox(
            phase_panel,
            textvariable=self.phase_window_var,
            values=tuple(PHASE_WINDOWS),
            state="readonly",
            width=7,
        )
        phase_window.grid(row=0, column=3, sticky="e", padx=(0, 6))
        phase_window.bind("<<ComboboxSelected>>", self._change_phase_window)
        ttk.Button(
            phase_panel,
            text="清空波形",
            command=self._clear_phase_waveform,
        ).grid(row=0, column=4, sticky="e")
        self.phase_waveform_canvas = tk.Canvas(
            phase_panel,
            height=400,
            background="#ffffff",
            highlightthickness=0,
        )
        self.phase_waveform_canvas.grid(
            row=1,
            column=0,
            columnspan=5,
            sticky="ew",
            pady=(8, 0),
        )
        self.phase_waveform_canvas.bind(
            "<Configure>", lambda _event: self._request_phase_waveform_redraw()
        )
        self.phase_history_scale = ttk.Scale(
            phase_panel,
            from_=0.0,
            to=1000.0,
            orient="horizontal",
            variable=self.phase_history_position_var,
            command=self._change_phase_history_position,
        )
        self.phase_history_scale.grid(
            row=2,
            column=0,
            columnspan=5,
            sticky="ew",
            pady=(4, 0),
        )

        self.control_log_text, self.control_log_scrollbar = self._create_log_box(logs, 2, "控制日志")

    def _toggle_diagnostics_panel(self) -> None:
        if self.show_diag_var.get():
            self.data_diag.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        else:
            self.data_diag.grid_remove()

    def _status_card(self, parent: ttk.Frame, col: int, title: str, value: tk.StringVar) -> ttk.Frame:
        card = ttk.Frame(parent, style="Panel.TFrame", padding=10)
        card.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 6, 0 if col == 5 else 6))
        ttk.Label(card, text=title, style="CardTitle.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(card, textvariable=value, style="CardValue.TLabel").grid(row=1, column=0, sticky="w", pady=(4, 0))
        return card

    def _create_log_box(self, parent: ttk.Frame, row: int, title: str) -> tuple[tk.Text, ttk.Scrollbar]:
        panel = ttk.Frame(parent, style="Panel.TFrame", padding=10)
        panel.grid(row=row, column=0, sticky="nsew", pady=(0, 8 if row == 0 else 0))
        panel.grid_rowconfigure(1, weight=1)
        panel.grid_columnconfigure(0, weight=1)
        ttk.Label(panel, text=title, style="Panel.TLabel").grid(row=0, column=0, sticky="w")
        scrollbar = ttk.Scrollbar(panel, orient="vertical")
        text = tk.Text(
            panel,
            height=8,
            wrap="none",
            relief="flat",
            background="#0f172a",
            foreground="#e5e7eb",
            insertbackground="#e5e7eb",
            font=("Consolas", 9),
            yscrollcommand=scrollbar.set,
        )
        text.grid(row=1, column=0, sticky="nsew", pady=(8, 0))
        text.bind("<MouseWheel>", lambda event, widget=text: self._scroll_log_text(event, widget))
        scrollbar.configure(command=text.yview)
        scrollbar.grid(row=1, column=1, sticky="ns", pady=(8, 0))
        return text, scrollbar

    def _resize_controls_canvas(self, event: tk.Event) -> None:
        self.controls_canvas.itemconfigure(self.controls_window, width=event.width)

    def _update_controls_scrollregion(self, _event: tk.Event) -> None:
        self.controls_canvas.configure(scrollregion=self.controls_canvas.bbox("all"))

    def _resize_content_canvas(self, event: tk.Event) -> None:
        self.content_canvas.itemconfigure(self.content_window, width=event.width)

    def _update_content_scrollregion(self, _event: tk.Event) -> None:
        self.content_canvas.configure(scrollregion=self.content_canvas.bbox("all"))

    def _bind_controls_mousewheel(self, _event: tk.Event) -> None:
        self.controls_canvas.bind_all("<MouseWheel>", self._scroll_controls)

    def _unbind_controls_mousewheel(self, _event: tk.Event) -> None:
        self.controls_canvas.unbind_all("<MouseWheel>")

    def _scroll_controls(self, event: tk.Event) -> None:
        self.controls_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _bind_content_mousewheel(self, _event: tk.Event) -> None:
        self.content_canvas.bind_all("<MouseWheel>", self._scroll_content)

    def _unbind_content_mousewheel(self, _event: tk.Event) -> None:
        self.content_canvas.unbind_all("<MouseWheel>")

    def _scroll_content(self, event: tk.Event) -> None:
        self.content_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _scroll_log_text(self, event: tk.Event, text: tk.Text) -> str:
        text.yview_scroll(int(-1 * (event.delta / 120)), "units")
        return "break"

    def clear_logs(self) -> None:
        self.control_log_lines.clear()
        self.spi_log_lines.clear()
        log_widgets = [self.control_log_text]
        if hasattr(self, "spi_log_text"):
            log_widgets.append(self.spi_log_text)
        for text in log_widgets:
            text.configure(state="normal")
            text.delete("1.0", "end")
            text.configure(state="disabled")
        self._last_data_diag_log_at = 0.0
        self._last_spi_diag_log_at = 0.0
        self._last_spi_diag_signature = None
        self._write_session_log("SYS", "UI log cleared")

    def refresh_ports(self) -> None:
        try:
            ports = self.control_serial.list_ports()
        except SerialDependencyError as exc:
            self._log_control(str(exc))
            self.control_port_combo.configure(values=())
            return
        labels = [label for _device, label in ports]
        self._ports = dict(zip(labels, [device for device, _label in ports], strict=True))
        self.control_port_combo.configure(values=labels)
        if labels and not self.control_port_var.get():
            preferred = next((label for label in labels if "SERIAL-A" in label.upper()), labels[0])
            self.control_port_var.set(preferred)

    def toggle_device_connection(self) -> None:
        if (
            self.control_serial.connection is not None
            or self.data_serial.connection is not None
            or self.spi_service.connection is not None
        ):
            self._invalidate_inputs("control", "data")
            self._finish_night_recording()
            self.control_serial.disconnect()
            self.data_serial.disconnect()
            self.spi_service.disconnect()
            self._log_control("已断开设备")
            self._update_data_diagnostics()
            self._update_connection_status()
            return

        label = self.control_port_var.get()
        port = getattr(self, "_ports", {}).get(label, label)
        if not port:
            messagebox.showwarning("连接设备", "请先选择控制/日志口")
            return

        try:
            baudrate = int(self.control_baud_var.get())
            self.control_serial.connect(port, baudrate)
            self.control_decoder = SerialStreamDecoder()
            self.control_serial.start_reader(self._receiver_callback("control"))
        except Exception as exc:
            self.control_serial.disconnect()
            self.data_serial.disconnect()
            self.spi_service.disconnect()
            self._update_data_diagnostics()
            self._update_connection_status()
            messagebox.showerror("连接失败", str(exc))
            return

        self._log_control(f"设备已连接 控制口 {port} @ {baudrate}")
        self._update_connection_status()

    def toggle_control_connection(self) -> None:
        if self.control_serial.connection is not None:
            self._invalidate_inputs("control")
            self._finish_night_recording()
            self.control_serial.disconnect()
            self._log_control("已断开控制口")
            self._update_connection_status()
            return

        label = self.control_port_var.get()
        port = getattr(self, "_ports", {}).get(label, label)
        if not port:
            messagebox.showwarning("控制口", "请先选择控制/日志口")
            return
        try:
            baudrate = int(self.control_baud_var.get())
            self.control_serial.connect(port, baudrate)
            self.control_decoder = SerialStreamDecoder()
            self.control_serial.start_reader(self._receiver_callback("control"))
        except Exception as exc:
            messagebox.showerror("连接失败", str(exc))
            return

        self._log_control(f"控制口已连接 {port} @ {baudrate}")
        self._update_connection_status()

    def toggle_data_connection(self) -> None:
        if self.data_serial.connection is not None:
            self._invalidate_inputs("data")
            self.data_serial.disconnect()
            self._log_spi("已断开HIF串口")
            self._update_connection_status()
            return

        label = self.data_port_var.get()
        port = getattr(self, "_ports", {}).get(label, label)
        if not port:
            messagebox.showwarning("HIF串口", "请先选择HIF串口")
            return
        try:
            baudrate = int(self.data_baud_var.get())
            if self.spi_service.connection is not None:
                self.spi_service.disconnect()
                self._log_spi("已断开SPI HIF")
            self.data_serial.connect(port, baudrate)
            self.data_decoder = SerialStreamDecoder()
            self._last_data_diag_log_at = 0.0
            self._last_data_diag_bytes = 0
            self._last_spi_diag_log_at = 0.0
            self._last_spi_diag_signature = None
            self._update_data_diagnostics()
            self.data_serial.start_reader(self._receiver_callback("data"))
        except Exception as exc:
            messagebox.showerror("连接失败", str(exc))
            return

        self._log_spi(f"HIF串口已连接 {port} @ {baudrate}")
        self._update_connection_status()

    def toggle_spi_connection(self) -> None:
        if self.spi_service.connection is not None:
            self._invalidate_inputs("data")
            self.spi_service.disconnect()
            self._log_spi("已断开SPI HIF")
            self._update_data_diagnostics()
            self._update_connection_status()
            return

        try:
            index = int(self.spi_index_var.get(), 0)
            clock_code = int(self.spi_clock_var.get(), 0)
            if self.data_serial.connection is not None:
                self.data_serial.disconnect()
                self._log_spi("已断开UART HIF")
            self.spi_service.connect(index=index, clock_code=clock_code)
            self.data_decoder = SerialStreamDecoder()
            self._last_data_diag_log_at = 0.0
            self._last_data_diag_bytes = 0
            self._last_spi_diag_log_at = 0.0
            self._last_spi_diag_signature = None
            self._update_data_diagnostics()
            self.spi_service.start_reader(self._receiver_callback("data"))
        except Exception as exc:
            messagebox.showerror("SPI连接失败", str(exc))
            return

        self._log_spi(f"SPI HIF已连接 CH347 index={index} clock_code={clock_code}")
        self._update_connection_status()

    def _update_connection_status(self) -> None:
        control = self.control_serial.connection.port if self.control_serial.connection is not None else "未连接"
        self.connection_var.set(f"控制口 {control}")
        if hasattr(self, "one_click_connect_button"):
            connected = (
                self.control_serial.connection is not None
                or self.data_serial.connection is not None
                or self.spi_service.connection is not None
            )
            self.one_click_connect_button.configure(text="断开设备" if connected else "一键连接")
        self._update_calibration_controls()

    def send_manual_command(self) -> None:
        if self._calibration_flow is not None:
            self._log_control("校准操作正在执行，手动命令已保留，请稍后发送。")
            return
        command = self.command_entry.get().strip()
        if command:
            self.send_command(command)
            self.command_entry.delete(0, "end")

    def send_command(self, command: str) -> None:
        if self._calibration_flow is not None:
            self._log_control("校准操作正在执行，请等待结果后再发送其他命令。")
            return
        try:
            commands = [part.strip() for part in command.splitlines() if part.strip()]
            for item in commands:
                self.control_serial.send_command(item)
                self._set_monitoring_state_for_command(item)
        except Exception as exc:
            messagebox.showwarning("发送失败", str(exc))
            return
        for item in commands:
            self._log_control(f"发→ {item}")

    def _update_calibration_controls(self) -> None:
        busy = self._calibration_flow is not None
        connected = self.control_serial.connection is not None
        for name in ("calibration_save_button", "calibration_verify_button"):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.configure(state="disabled" if busy or not connected else "normal")
        for widget in getattr(self, "_control_command_buttons", ()):
            widget.configure(state="disabled" if busy else "normal")

    def _cancel_calibration_timer(self) -> None:
        if self._calibration_after_id is not None:
            self.after_cancel(self._calibration_after_id)
            self._calibration_after_id = None

    def _cancel_calibration(self, reason: str) -> None:
        self._cancel_calibration_timer()
        flow = self._calibration_flow
        if flow is not None:
            flow.fail(reason)
            self.calibration_status_var.set(flow.message)
            self._log_control(flow.message)
        else:
            self.calibration_status_var.set(reason)
        self._calibration_flow = None
        self._update_calibration_controls()

    def _begin_calibration_operation(self, *, save: bool) -> bool:
        if self._calibration_flow is not None:
            return False
        if self.control_serial.connection is None:
            self.calibration_status_var.set("请先连接控制口；尚未发送命令。")
            return False
        if self._mount_pending is not None:
            self.calibration_status_var.set("安装参数操作尚未结束，请稍后重试。")
            return False
        if save and self._firmware_marker not in (
            "未捕获启动标识", "UART_CALIB_STORE_20261029_V6",
            "UART_BASEFIX_20261102_V7", "UART_HEART_PORT_20261102_V8",
            "UART_HEART_RUNTIME_20261104_V9", "UART_HEART_FPU_20261104_V10",
            "UART_HEART_PUBLISH_20261105_V11", "UART_HEART_ALIGN_20261105_V12",
            "UART_HEART_CAPACITY_20261106_V13", "UART_HEART_NUMERIC_20261106_V14",
            "UART_HEART_IQCAP_20261106_V15", "UART_HEART_FRONT_20261110_V16",
            "UART_HEART_ASYNC_20261110_V17", "UART_HEART_TARGET_20261110_V18",
            "UART_HEART_MIGRATION_20261111_V19", "UART_HOME_RSP_20261111_V20"
        ):
            self.calibration_status_var.set("当前固件未确认支持永久保存，请核对V6/V7版本。")
            return False
        self._calibration_flow = CalibrationFlow(save=save)
        self._update_calibration_controls()
        self._log_control("开始一键永久保存原板校准参数。" if save else "开始读取校准记录与当前参数（不写入）。")
        self._send_calibration_step()
        return self._calibration_flow is not None

    def _send_calibration_step(self) -> None:
        self._cancel_calibration_timer()
        flow = self._calibration_flow
        if flow is None or not flow.active:
            return
        if self.control_serial.connection is None:
            self._cancel_calibration("连接已断开，请重新读取校验")
            return
        command = flow.command
        self.calibration_status_var.set(flow.progress)
        try:
            self.control_serial.send_command(command)
            self._set_monitoring_state_for_command(command)
            self._log_control(f"发→ {command}")
        except Exception as exc:
            self._cancel_calibration(f"发送失败：{exc}")
            return
        self._calibration_after_id = self.after(
            10000, lambda f=flow, c=command: self._calibration_timeout(f, c)
        )

    def _calibration_timeout(self, flow, command) -> None:
        if self._calibration_flow is not flow or flow.command != command:
            return
        self._calibration_after_id = None
        flow.timeout()
        self._finish_calibration_operation()

    def _finish_calibration_operation(self) -> None:
        self._cancel_calibration_timer()
        flow = self._calibration_flow
        if flow is None:
            return
        self.calibration_status_var.set(flow.message)
        self._log_control(flow.message)
        self._calibration_flow = None
        self._update_calibration_controls()

    def _handle_calibration_response(self, line: str) -> None:
        flow = self._calibration_flow
        if flow is None or not flow.feed(line):
            return
        if not flow.active:
            self._finish_calibration_operation()
            return
        self._cancel_calibration_timer()
        self.calibration_status_var.set(flow.progress)
        # Send after the current RX batch is drained; no synchronous sleeps.
        self._calibration_after_id = self.after_idle(self._send_calibration_step)

    def _receiver_callback(self, source):
        self._input_generation[source] += 1
        if source == "control":
            self._cancel_calibration("连接已变化，请读取校准参数。")
            self._allow_passive_recording = True
            self._firmware_marker = "未捕获启动标识"
            self.dashboard.set_firmware(self._firmware_marker)
            self._forget_mount_confirmation("连接已变化，安装参数待读取或应用")
        generation = self._input_generation[source]
        return lambda event: self.event_queue.put((source, generation, event))

    def _invalidate_inputs(self, *sources):
        for source in sources:
            self._input_generation[source] += 1
        if "control" in sources:
            self._device_heart_source = False
            self._device_heart_last_packet = None
            self._device_heart_confirm_id = None
            self._device_heart_confirm_epoch = None
            self._cancel_calibration("控制口已断开，保存状态待校验。")
            self._allow_passive_recording = False
            self._monitoring_active = False
            self.dashboard.set_target(None)
            self.dashboard.tick(connected=False, monitoring=False)
            self._forget_mount_confirmation("连接已断开，安装参数未确认")

    def _drain_events(self) -> None:
        started_at = self._monotonic()
        processed = 0
        try:
            while (
                processed < EVENT_DRAIN_MAX_ITEMS
                and self._monotonic() - started_at < EVENT_DRAIN_BUDGET_S
            ):
                event = self.event_queue.get_nowait()
                processed += 1
                source, generation, serial_event = event
                if generation != self._input_generation[source]:
                    continue
                if serial_event.kind == "rx" and isinstance(serial_event.payload, bytes):
                    self._handle_rx(source, serial_event.payload)
                elif serial_event.kind == "status" and source == "data":
                    self._update_data_diagnostics()
                    self._log_spi_diagnostics_if_needed()
                elif serial_event.kind == "error":
                    label = "控制口" if source == "control" else "HIF"
                    if source == "control":
                        self._cancel_calibration("控制口发生错误，请读取校验。")
                        self._log_control(f"{label}错误: {serial_event.payload}")
                    else:
                        self._log_spi(f"{label}错误: {serial_event.payload}")
        except queue.Empty:
            pass
        except Exception as exc:
            self._cancel_calibration("接收处理异常，请重新读取校验。")
            self._recording_error = f"接收处理异常: {type(exc).__name__}: {exc}"
            self._log_control(self._recording_error)
        finally:
            # Keep draining after any one failed event; otherwise a disk failure
            # could silently stop all subsequent serial processing.
            self.after(5 if not self.event_queue.empty() else 40, self._drain_events)
        self._expire_pointcloud_if_needed()

    def _handle_rx(self, source: str, data: bytes) -> None:
        decoder = self.control_decoder if source == "control" else self.data_decoder
        lines, packets = decoder.feed(data)
        if source == "data":
            self._update_data_diagnostics()
            self._log_data_diagnostics_if_needed()
        if source == "control":
            for line in lines:
                if line.startswith(("Welcome to use POSSUMIC", "SLEEP_FW_READY")):
                    self.dashboard.reset_display_filters()
                if line.startswith("Welcome to use POSSUMIC"):
                    if self._device_heart_source:
                        self._latest_heart_rate = 0
                        self._latest_heart_rate_at = None
                        self.heart_rate_estimator.reset()
                    self._device_heart_source = False
                    self._device_heart_last_packet = None
                    self._device_heart_confirm_id = None
                    self._device_heart_confirm_epoch = None
                if line.startswith("FW_VERIFY_VERSION="):
                    self.dashboard.reset_display_filters()
                    self._cancel_calibration("设备启动，请读取校准参数。")
                    self._forget_mount_confirmation("设备启动：安装参数已重置，需重新读取或应用")
                    self._firmware_marker = line.split("=", 1)[1].strip()
                    previous_device_source = self._device_heart_source
                    self._device_heart_source = self._firmware_marker in (
                        "UART_HEART_PORT_20261102_V8", "UART_HEART_RUNTIME_20261104_V9",
                        "UART_HEART_FPU_20261104_V10", "UART_HEART_PUBLISH_20261105_V11",
                        "UART_HEART_ALIGN_20261105_V12", "UART_HEART_CAPACITY_20261106_V13",
                        "UART_HEART_NUMERIC_20261106_V14", "UART_HEART_IQCAP_20261106_V15",
                        "UART_HEART_FRONT_20261110_V16", "UART_HEART_ASYNC_20261110_V17",
                        "UART_HEART_TARGET_20261110_V18", "UART_HEART_MIGRATION_20261111_V19", "UART_HOME_RSP_20261111_V20")
                    self._clear_home_heart_display()
                    self._device_heart_last_packet = None
                    self._device_heart_confirm_id = None
                    self._device_heart_confirm_epoch = None
                    if self._device_heart_source or previous_device_source:
                        self._latest_heart_rate = 0
                        self._latest_heart_rate_at = None
                        self.heart_rate_estimator.reset()
                        self.status_vars["heart_rate"].set("设备端正在建立心率结果" if self._device_heart_source else "等待安静数据")
                    self.dashboard.set_firmware(self._firmware_marker)
                    if self._night_recording:
                        self.night_recorder.set_metadata("firmware_marker", self._firmware_marker)
                if line.startswith("TARGET "):
                    self.dashboard.set_target(parse_target_line(line, self._wall_time()))
                config_line = line.removeprefix("psic:/$ ").strip()
                if config_line.startswith("SLEEPCFG "):
                    self._handle_mount_response(config_line)
                if line.startswith("HRSHOW "):
                    self._handle_device_show_line(line)
                elif line.startswith("HRDEV "):
                    self._handle_device_heart_line(line)
                elif line.startswith("HRRAW "):
                    self._handle_heart_raw_line(line)
                elif line.startswith(("HRIQ ", "HFF ")):
                    # Full scan goes to disk; do not flood text widgets or
                    # mistake capture frames for extra heart measurements.
                    self._write_session_log("HFF" if line.startswith("HFF ") else "HRIQ", line)
                else:
                    self._log_control(f"控制收← {line}")
                    self._update_sleep_status(line)
                self._handle_calibration_response(config_line)
        if packets:
            latest = packets[-1]
            self._handle_pointcloud_packet(latest)

    def _start_night_recording(self, timestamp=None):
        if self._night_recording:
            self._finish_night_recording()
        now = self._wall_time() if timestamp is None else timestamp
        self.night_recorder.start({
            "host_version": "MONITOR_WORKBENCH_20261029_REPORT_V3",
            "host_build": HOST_BUILD_MARKER,
            "source_log": str(self.log_file_path),
            "expected_interval_s": 5.0,
            "firmware_marker": self._firmware_marker,
            "control_port": self.control_port_var.get(), "baudrate": self.control_baud_var.get(),
            "installation": dict(self._installation_info),
            "device_mount_confirmed": asdict(self._device_mount) if self._device_mount is not None else None,
            "zone_reference_cm": {"x": [-50, 50], "y": [50, 180], "z": [-70, 70]},
            "zone_authority": "设备已回传确认，见device_mount_confirmed" if self._device_mount is not None else "源码默认参考，未读回设备配置",
        }, timestamp=now)
        self._night_recording = True
        self._recording_error = ""
        self.dashboard.reset_recording()

    def _finish_night_recording(self):
        if not self._night_recording:
            return
        try:
            path = self.night_recorder.finish(timestamp=self._wall_time())
            if path:
                self._latest_night_report = path
                self._log_control(f"整次监测报告: {path}")
                if not self._report_closed:
                    self._queue_monitoring_report(self.night_recorder.csv_path, open_when_ready=False)
                else:
                    # A daemon worker cannot be relied on after the Tk process
                    # exits; finish this last report before closing the app.
                    try:
                        html_path = write_monitoring_report(self.night_recorder.csv_path)
                        self._log_control(f"监测图文报告: {html_path}")
                    except Exception as exc:
                        self._log_control(f"图文报告生成失败（原始CSV保留）: {exc}")
        except OSError as exc:
            self._recording_error = f"整次监测保存失败: {exc}"
            self._log_control(f"整次监测保存失败: {exc}")
        finally:
            self._night_recording = False

    def _open_replay(self):
        path = filedialog.askopenfilename(parent=self, title="回放已保存的SLEEP日志（不连接设备）",
            initialdir=str(self.log_dir), filetypes=[("雷达原始日志", "*.txt"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            try:
                from .replay_window import ReplayWindow
            except ImportError:
                from replay_window import ReplayWindow
            ReplayWindow(self, Path(path))
        except Exception as exc:
            messagebox.showerror("打开回放", str(exc), parent=self)

    def _open_log_folder(self):
        self.log_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(self.log_dir))

    def _open_night_report(self):
        if self._night_recording:
            path = self.night_recorder.csv_path
            if path is not None:
                self._queue_monitoring_report(path, live=True, open_when_ready=True)
            return
        path = self.night_recorder.csv_path
        if path is not None and not path.is_file():
            path = None
        if path is None and self._latest_night_report is not None:
            previous = self._latest_night_report
            candidate = previous.with_name(previous.stem.removesuffix("_report") + ".csv")
            if candidate.is_file():
                path = candidate
        if path is None:
            candidates = sorted(self.log_dir.glob("mrs6130_night_*.csv"), key=lambda p: p.stat().st_mtime)
            path = candidates[-1] if candidates else None
        if path is None:
            messagebox.showinfo("监测报告", "尚无整次监测CSV。开始测试后会自动记录，停止后生成图文报告。", parent=self)
            return
        self._queue_monitoring_report(path, open_when_ready=True)

    def _queue_monitoring_report(self, path, *, live=False, open_when_ready=False):
        if self._report_closed:
            return
        path = Path(path)
        key = (str(path.resolve()), bool(live))
        if key in self._report_jobs:
            self._report_jobs[key]["open"] |= open_when_ready
            return
        self._report_jobs[key] = {"open": open_when_ready}
        snapshot_at = self._wall_time() if live else None
        if open_when_ready:
            self._log_control("正在后台生成监测图文报告，完成后自动打开。")

        def generate():
            try:
                report = write_monitoring_report(path, live=live, snapshot_at=snapshot_at)
                self._report_results.put((key, report, None))
            except Exception as exc:
                self._report_results.put((key, None, f"{type(exc).__name__}: {exc}"))

        try:
            threading.Thread(target=generate, name="monitoring-report", daemon=True).start()
        except Exception as exc:
            self._report_jobs.pop(key, None)
            self._log_control(f"图文报告任务启动失败（原始CSV保留）: {exc}")
            if open_when_ready:
                messagebox.showerror("生成监测报告", str(exc), parent=self)
            return
        if self._report_after_id is None:
            self._report_after_id = self.after(80, self._poll_monitoring_reports)

    def _poll_monitoring_reports(self):
        self._report_after_id = None
        if self._report_closed:
            return
        while True:
            try:
                key, path, error = self._report_results.get_nowait()
            except queue.Empty:
                break
            job = self._report_jobs.pop(key, None)
            if job is None:
                continue
            if error is not None:
                self._log_control(f"图文报告生成失败（原始CSV保留）: {error}")
                if job["open"]:
                    messagebox.showerror("生成监测报告", error, parent=self)
                continue
            self._log_control(f"监测图文报告: {path}")
            if job["open"]:
                try:
                    os.startfile(str(path))
                except OSError as exc:
                    messagebox.showerror("打开监测报告", f"报告已生成：{path}\n打开失败：{exc}", parent=self)
        if self._report_jobs:
            self._report_after_id = self.after(80, self._poll_monitoring_reports)

    def _mark_scene(self, text):
        if not self._night_recording:
            messagebox.showinfo("现场标记", "开始测试并收到数据后，再记录真实动作时间。", parent=self)
            return
        self.night_recorder.add_event(text, timestamp=self._wall_time())
        self._log_control(f"SCENE_MARK {text}（人工现场标记，不修改算法状态）")

    def _save_installation_metadata(self, settings):
        self._installation_info = dict(settings)
        if self._night_recording:
            self.night_recorder.set_metadata("installation", dict(settings))
            self.night_recorder.add_event("安装信息更新", timestamp=self._wall_time())

    def _forget_mount_confirmation(self, text):
        self._mount_pending = None
        self._device_mount = None
        self.dashboard.set_mount_pending(False)
        self.dashboard.set_device_config(None, text)

    def _apply_mount_settings(self, settings):
        try:
            height, pitch = mount_values_from_settings(settings)
        except ValueError as exc:
            messagebox.showwarning("安装参数", str(exc), parent=self)
            return False
        return self._begin_mount_transaction("mount", height=height, pitch=pitch)

    def _query_mount_settings(self):
        return self._begin_mount_transaction("get")

    def _disable_mount_settings(self):
        return self._begin_mount_transaction("off")

    def _begin_mount_transaction(self, kind, *, height=None, pitch=None):
        if self._calibration_flow is not None:
            self._log_control("校准操作正在执行，安装参数命令尚未发送。")
            return False
        if self.control_serial.connection is None:
            self.dashboard.set_mount_pending(False, "本地已保存；未连接雷达，尚未应用")
            messagebox.showinfo("尚未应用", "请先连接控制口，再点“保存并应用到雷达”。", parent=self)
            return False
        if self._mount_pending is not None:
            return False
        self._mount_request_sequence = self._mount_request_sequence % 2147483647 + 1
        request_id = self._mount_request_sequence
        self._mount_pending = {"id": request_id, "kind": kind, "height": height, "pitch": pitch, "retries": 0}
        command = f"sleepcfg mount {height} {pitch} {request_id}" if kind == "mount" else f"sleepcfg {kind} {request_id}"
        self.dashboard.set_mount_pending(True, "等待雷达回传确认；尚未标记为已应用")
        try:
            if kind != "get":
                self.control_serial.send_command("mmwc stop")
                self._set_monitoring_state_for_command("mmwc stop")
                self._log_control("发→ mmwc stop（调整安装参数，先保存本次监测）")
            self.control_serial.send_command(command)
            self._log_control(f"发→ {command}")
        except Exception as exc:
            self._mount_pending = None
            self.dashboard.set_mount_pending(False, f"发送失败，尚未应用：{exc}")
            self._log_control(f"安装参数发送失败: {exc}")
            return False
        self.after(5000, lambda rid=request_id: self._mount_transaction_timeout(rid))
        return True

    def _mount_transaction_timeout(self, request_id):
        if self._mount_pending is None or self._mount_pending["id"] != request_id:
            return
        self._mount_pending = None
        # The device might have received the request; do not keep a stale
        # configuration after losing its acknowledgement.
        self._device_mount = None
        self.dashboard.set_device_config(None)
        self.dashboard.set_mount_pending(False, "未收到参数确认：检查连接；需V4固件，可重新读取")
        self._log_control("SLEEPCFG 超时：未确认参数已应用；请检查V4固件或重新读取")

    def _handle_mount_response(self, line):
        response = parse_mount_response(line)
        pending = self._mount_pending
        if response is None or pending is None or response.request_id != pending["id"]:
            return
        if response.ret == -2 and pending["kind"] != "get" and pending["retries"] < 3:
            pending["retries"] += 1
            self.dashboard.set_mount_pending(True, "正在等待雷达完成当前帧；尚未确认应用")
            self.after(200 * pending["retries"], lambda rid=pending["id"]: self._retry_mount_transaction(rid))
            return
        self._mount_pending = None
        if response.ret != 0:
            if response.ret == -3:
                self._device_mount = None
                self.dashboard.set_device_config(None)
            messages = {-1: "参数格式或范围不正确", -2: "雷达仍在运行，请停止测试后重试", -3: "当前不是支持的芯片竖装坐标，请核对安装模式"}
            self.dashboard.set_mount_pending(False, "雷达拒绝应用：" + messages.get(response.ret, f"错误{response.ret}"))
            return
        cfg = response.config
        expected = pending["kind"]
        if expected == "mount" and (not cfg.enabled or cfg.height_cm != pending["height"] or cfg.pitch_deg != pending["pitch"]):
            self._device_mount = None
            self.dashboard.set_device_config(None)
            self.dashboard.set_mount_pending(False, "设备回传值与本次填写不一致，尚未确认应用")
            return
        if expected == "off" and cfg.enabled:
            self._device_mount = None
            self.dashboard.set_device_config(None)
            self.dashboard.set_mount_pending(False, "设备未确认关闭补偿，请重新读取")
            return
        self._device_mount = cfg
        self.dashboard.set_mount_pending(False)
        self.dashboard.set_device_config(cfg)
        self._log_control(f"SLEEPCFG 已确认 FRAME={cfg.frame} HEIGHT_CM={cfg.height_cm} PITCH_DEG={cfg.pitch_deg}")
        if self._night_recording:
            self.night_recorder.set_metadata("device_mount_confirmed", asdict(cfg))

    def _retry_mount_transaction(self, request_id):
        pending = self._mount_pending
        if pending is None or pending["id"] != request_id:
            return
        if self.control_serial.connection is None:
            self._forget_mount_confirmation("连接已断开，参数未确认")
            return
        command = f"sleepcfg mount {pending['height']} {pending['pitch']} {request_id}" if pending["kind"] == "mount" else f"sleepcfg off {request_id}"
        try:
            self.control_serial.send_command(command)
            self._log_control(f"发→ {command}（等待停止后重试{pending['retries']}/3）")
        except Exception as exc:
            self._forget_mount_confirmation(f"发送失败，参数未确认：{exc}")

    def _update_data_diagnostics(self) -> None:
        diag = self.data_decoder.diagnostics
        spi_active = self.spi_service.connection is not None
        spi_diag = self.spi_service.diagnostics
        self.data_diag_vars["bytes"].set(str(diag.total_bytes))
        self.data_diag_vars["spi"].set(self._format_spi_diagnostics() if spi_active else "--")
        self.data_diag_vars["magic"].set(str(diag.total_magic_bytes))
        self.data_diag_vars["packets"].set(f"{diag.parsed_packets}/{diag.parsed_points}")
        if diag.last_msg_id is None:
            self.data_diag_vars["last_msg"].set("--")
        else:
            marker = "点云" if diag.last_msg_id == HIF_MSG_ID_OBJECTS else "非点云"
            self.data_diag_vars["last_msg"].set(f"0x{diag.last_msg_id:02X} {marker} len={diag.last_payload_len}")

        parse_parts = []
        if diag.checksum_failures:
            parse_parts.append(f"校验失败 {diag.checksum_failures}")
        if diag.ignored_packets:
            parse_parts.append(f"非点云包 {diag.ignored_packets}")
        if diag.pending_frame_expected:
            parse_parts.append(f"等待 {diag.pending_frame_bytes}/{diag.pending_frame_expected}")
        if spi_active and not diag.total_bytes and spi_diag.timeouts:
            if spi_diag.all_ff_reads:
                parse_parts.append(f"SPI全FF {spi_diag.all_ff_reads}")
            elif spi_diag.all_zero_reads:
                parse_parts.append(f"SPI全00 {spi_diag.all_zero_reads}")
            else:
                parse_parts.append(f"SPI超时 {spi_diag.timeouts}")
        if not parse_parts:
            parse_parts.append(f"缓存 {diag.hif_buffer_len}")
        self.data_diag_vars["parse"].set(" / ".join(parse_parts))
        last_hex = diag.last_chunk_hex
        if not last_hex and spi_active:
            last_hex = spi_diag.last_rx_hex
        self.data_diag_vars["hex"].set(last_hex or "--")

    def _format_spi_diagnostics(self) -> str:
        diag = self.spi_service.diagnostics
        parts = [
            f"poll={diag.poll_attempts}",
            f"timeout={diag.timeouts}",
            f"frame={diag.frames}",
            f"tx={diag.tx_bytes}",
            f"raw={diag.rx_bytes}",
            f"A5={diag.rx_magic_bytes}",
        ]
        if diag.all_ff_reads:
            parts.append(f"FF={diag.all_ff_reads}")
        if diag.all_zero_reads:
            parts.append(f"00={diag.all_zero_reads}")
        if diag.last_error:
            parts.append(f"err={diag.last_error[:36]}")
        return " ".join(parts)

    def _log_spi_diagnostics_if_needed(self) -> None:
        if self.spi_service.connection is None:
            return
        diag = self.spi_service.diagnostics
        signature = (
            diag.poll_attempts,
            diag.timeouts,
            diag.frames,
            diag.tx_bytes,
            diag.rx_bytes,
            diag.rx_magic_bytes,
            diag.all_ff_reads,
            diag.all_zero_reads,
            diag.last_rx_hex,
            diag.last_error,
        )
        if signature == self._last_spi_diag_signature:
            return
        now = time.monotonic()
        if not diag.last_error and now - self._last_spi_diag_log_at < 1.0:
            return
        self._last_spi_diag_signature = signature
        self._last_spi_diag_log_at = now
        self._log_spi(f"SPI状态 {self._format_spi_diagnostics()} last_rx={diag.last_rx_hex or '--'}")

    def _log_data_diagnostics_if_needed(self) -> None:
        diag = self.data_decoder.diagnostics
        if diag.total_bytes == self._last_data_diag_bytes:
            return
        now = time.monotonic()
        should_log = diag.parsed_packets > 0 or now - self._last_data_diag_log_at >= 1.0
        if not should_log:
            return
        self._last_data_diag_log_at = now
        self._last_data_diag_bytes = diag.total_bytes
        self._log_spi(
            "HIF RX "
            f"bytes={diag.total_bytes} A5={diag.total_magic_bytes} "
            f"hif={diag.parsed_packets} points={diag.parsed_points} "
            f"bad_checksum={diag.checksum_failures} hex={diag.last_chunk_hex or '--'}"
        )

    def _update_clock(self) -> None:
        current = datetime.fromtimestamp(self._wall_time())
        self.current_time_var.set(f"当前时间 {current:%Y-%m-%d %H:%M:%S}")
        self._update_data_quality()
        self._refresh_device_hold_label()
        self.dashboard.tick(connected=self.control_serial.connection is not None,
            monitoring=self._monitoring_active, summary=self.night_recorder.summary(),
            csv_path=self.night_recorder.csv_path)
        if self._recording_error:
            self.dashboard.values["recording"].set(self._recording_error + "；请保留原始TXT并检查磁盘。")
        self.after(1000, self._update_clock)

    def _set_monitoring_state_for_command(self, command: str) -> None:
        normalized = " ".join(command.lower().split())
        now = self._monotonic()
        if normalized == "mmwc start":
            self.dashboard.reset_display_filters()
            self._allow_passive_recording = True
            self._begin_monitoring_log()
            self._start_night_recording(self._wall_time())
            self._monitoring_active = True
            self._monitoring_started_at = now
            self._last_radar_data_at = None
            self._stream_gap_active = False
            self._stream_gap_started_at = None
            self._stream_gap_counted_for_session = False
        elif normalized == "mmwc stop" or normalized == "mmwc report disable":
            self.dashboard.reset_display_filters()
            self._allow_passive_recording = False
            self._finish_night_recording()
            self._finish_stream_gap(now)
            self._monitoring_active = False

    def _mark_radar_data(self) -> None:
        now = self._monotonic()
        if self._stream_gap_active:
            duration = max(now - (self._stream_gap_started_at or now), 0.0)
            if self._stream_gap_counted_for_session:
                self._session_stream_gap_seconds += duration
            self._log_control(f"数据流已恢复，中断约{duration:.1f}秒")
        self._stream_gap_active = False
        self._stream_gap_started_at = None
        self._stream_gap_counted_for_session = False
        self._last_radar_data_at = now

    def _finish_stream_gap(self, now: float | None = None) -> None:
        if not self._stream_gap_active:
            return
        current = self._monotonic() if now is None else now
        duration = max(current - (self._stream_gap_started_at or current), 0.0)
        if self._stream_gap_counted_for_session:
            self._session_stream_gap_seconds += duration
        self._stream_gap_active = False
        self._stream_gap_started_at = None
        self._stream_gap_counted_for_session = False

    def _update_data_quality(self) -> None:
        connected = self.control_serial.connection is not None
        now = self._monotonic()
        if self._last_radar_data_at is not None:
            age = max(now - self._last_radar_data_at, 0.0)
        elif self._monitoring_started_at is not None:
            age = max(now - self._monitoring_started_at, 0.0)
        else:
            age = None

        state = stream_health_state(
            connected=connected,
            monitoring=self._monitoring_active,
            age_seconds=age,
        )
        if state == "interrupted" and not self._stream_gap_active:
            self._stream_gap_active = True
            self._stream_gap_started_at = self._last_radar_data_at or self._monitoring_started_at or now
            self._stream_gap_counted_for_session = self._last_status_in_bed
            if self._stream_gap_counted_for_session:
                self._session_stream_gap_count += 1
            serial_rx_age = (
                max(now - self.control_serial.last_rx_at, 0.0)
                if self.control_serial.last_rx_at is not None
                else None
            )
            serial_rx_text = f"{serial_rx_age:.1f}秒" if serial_rx_age is not None else "无记录"
            reader_text = "运行" if self.control_serial.reader_alive else "停止"
            self._log_control(
                "数据断流告警：超过10秒未收到SLEEP/HRRAW | "
                f"串口线程={reader_text} 队列={self.event_queue.qsize()} "
                f"最近字节={serial_rx_text} 累计字节={self.control_serial.total_rx_bytes}"
            )

        heart_stats = calculate_heart_session_stats(
            self._session_heart_attempts, self._session_heart_values
        )
        breath_coverage = (
            int(self._latest_sleep_status.breath_rate_output_ratio)
            if self._latest_sleep_status is not None
            else 0
        )
        coverage = f"BR {breath_coverage}% | HR {heart_stats.coverage_percent}%"
        labels = {
            "disconnected": "串口未连接",
            "stopped": "监测已停止",
            "waiting": "等待雷达数据",
            "delayed": f"数据延迟 {age:.1f}秒" if age is not None else "数据延迟",
            "interrupted": f"数据中断 {age:.1f}秒" if age is not None else "数据中断",
            "normal": f"数据正常 {age:.1f}秒" if age is not None else "数据正常",
        }
        self.status_vars["data_quality"].set(f"{labels[state]} | {coverage}")

    def _reset_session_metrics(self, bed_exit_count: int = 0) -> None:
        self._last_session_summary_exit_count = max(int(bed_exit_count), 0)
        self._session_heart_attempts = 0
        self._session_heart_values.clear()
        self._session_breath_rates.clear()
        self.heart_history.clear()
        self.phase_waveform.clear("新会话，等待HRRAW数据")
        self._latest_heart_rate = 0
        self._latest_heart_rate_at = None
        self._last_ten_minute_report_bucket = 0
        self._last_monitoring_alerts = ()
        self._session_records.clear()
        self._session_csv_path = None
        self._session_report_path = None
        self._sleep_onset_tracker.reset()
        self._session_stream_gap_count = 0
        self._session_stream_gap_seconds = 0.0
        self.status_vars["heart_summary"].set("等待有效心率")
        self.status_vars["ten_minute_summary"].set("数据积累中")
        self.status_vars["sleep_quality"].set("记录不足4小时，暂不评分")
        self.status_vars["session_alert"].set("监测中，暂不生成睡眠评分")
        self.status_vars["session_report"].set("监测中")
        self._request_phase_waveform_redraw()

    def _update_heart_summary(self) -> None:
        stats = calculate_heart_session_stats(
            self._session_heart_attempts, self._session_heart_values
        )
        if stats.valid_count == 0:
            self.status_vars["heart_summary"].set(
                f"有效0/{stats.attempts} | 覆盖{stats.coverage_percent}%"
            )
            return
        self.status_vars["heart_summary"].set(
            f"均{stats.average_bpm:.1f} | {stats.minimum_bpm}-{stats.maximum_bpm} | "
            f"{stats.valid_count}/{stats.attempts}({stats.coverage_percent}%)"
        )

    def _record_heart_estimate(self, bpm: int | None, timestamp: float, *, confirmed_at: float | None = None) -> None:
        self._session_heart_attempts += 1
        if bpm is not None and bpm > 0:
            self._session_heart_values.append(bpm)
            self.heart_history.append((timestamp, bpm))
            self._latest_heart_rate = bpm
            self._latest_heart_rate_at = timestamp if confirmed_at is None else confirmed_at
        cutoff = timestamp - self._sleep_history_window_s
        while self.heart_history and self.heart_history[0][0] < cutoff:
            self.heart_history.popleft()
        self._update_heart_summary()
        self._update_ten_minute_summary(timestamp=timestamp)
        self._draw_sleep_trend()

    def _calculate_session_sleep_quality(self, status):
        onset_latency_seconds = None
        if self._session_bed_enter_at is not None and self._session_first_sleep_at is not None:
            onset_latency_seconds = max(
                (self._session_first_sleep_at - self._session_bed_enter_at).total_seconds(),
                0.0,
            )
        return calculate_sleep_quality_score(
            in_bed_frames=status.in_bed_frames,
            likely_sleep_frames=status.likely_sleep_frames,
            sleep_interruptions=status.sleep_interruption_count,
            sleep_turns=status.sleep_turn_count,
            active_ratio=status.active_ratio,
            breath_valid_ratio=status.breath_valid_ratio,
            breath_output_ratio=status.breath_rate_output_ratio,
            breath_rates=self._session_breath_rates,
            onset_latency_seconds=onset_latency_seconds,
            stream_gap_count=self._session_stream_gap_count,
        )

    def _update_ten_minute_summary(
        self,
        status=None,
        *,
        timestamp: float | None = None,
        log_if_due: bool = False,
    ) -> None:
        now = self._wall_time() if timestamp is None else timestamp
        session_start = (
            self._session_bed_enter_at.timestamp()
            if self._session_bed_enter_at is not None
            else None
        )
        summary = calculate_ten_minute_summary(
            self.sleep_history,
            self.heart_history,
            now,
            session_start=session_start,
        )
        if summary.record_count == 0:
            self.status_vars["ten_minute_summary"].set("等待在床数据")
            return

        state_text = {
            0: "离床",
            1: "活动",
            2: "安静",
            3: "入睡",
        }.get(summary.sleep_state, "--")
        breath_text = (
            str(round(summary.average_breath_rate))
            if summary.average_breath_rate is not None
            else "--"
        )
        heart_text = (
            str(round(summary.average_heart_rate))
            if summary.average_heart_rate is not None
            else "--"
        )
        text = (
            f"{state_text} | BR{breath_text} HR{heart_text} | 翻{summary.turn_count} | "
            f"大{summary.large_motion_percent}% 小{summary.small_motion_percent}%"
        )
        self.status_vars["ten_minute_summary"].set(text)

        if not log_if_due or status is None or not status.in_bed:
            return
        report_bucket = status.in_bed_frames // TEN_MINUTE_FRAMES
        if report_bucket <= self._last_ten_minute_report_bucket:
            return
        self._last_ten_minute_report_bucket = report_bucket
        self._log_control(f"十分钟综合[{report_bucket * 10}分钟]: {text}")

    def _update_monitoring_alert(self, status, timestamp: float) -> str:
        heart_stats = calculate_heart_session_stats(
            self._session_heart_attempts, self._session_heart_values
        )
        heart_age = (
            max(timestamp - self._latest_heart_rate_at, 0.0)
            if self._latest_heart_rate_at is not None
            else None
        )
        alerts = evaluate_monitoring_alerts(
            in_bed=status.in_bed,
            is_active=status.is_active,
            in_bed_frames=status.in_bed_frames,
            out_bed_frames=status.out_bed_frames,
            had_bed_session=status.bed_enter_count > 0,
            breath_rate=status.breath_rate,
            breath_absent_frames=status.breath_absent_streak,
            breath_output_ratio=status.breath_rate_output_ratio,
            heart_attempts=heart_stats.attempts,
            heart_valid_count=heart_stats.valid_count,
            heart_age_seconds=heart_age,
        )

        if alerts:
            text = "提醒：" + "；".join(alerts)
        elif status.in_bed:
            text = "监测正常，暂不生成睡眠评分"
        elif status.session_end:
            text = session_duration_notice(status.in_bed_frames)
        else:
            text = "等待入床"
        self.status_vars["session_alert"].set(text)

        if alerts != self._last_monitoring_alerts:
            if alerts:
                self._log_control(f"监测提醒: {'；'.join(alerts)}")
            elif self._last_monitoring_alerts:
                self._log_control("监测提醒已恢复")
            self._last_monitoring_alerts = alerts
        return text

    def _record_session_row(
        self,
        status,
        timestamp: float,
        motion_score: int,
        alert_text: str,
    ) -> None:
        is_first_exit_row = (
            bool(self._session_records)
            and status.session_end
            and status.bed_exit_count != self._last_session_summary_exit_count
        )
        if not status.in_bed and not is_first_exit_row:
            return

        current = datetime.fromtimestamp(timestamp)
        if self._session_csv_path is None:
            self._session_csv_path = self.log_dir / (
                f"mrs6130_session_{current:%Y%m%d_%H%M%S}.csv"
            )
        heart_age = (
            round(max(timestamp - self._latest_heart_rate_at, 0.0), 1)
            if self._latest_heart_rate_at is not None
            else -1
        )
        self._session_records.append(
            {
                "time": current.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                "elapsed_s": round(max(timestamp-self._session_bed_enter_at.timestamp(), 0.0), 1)
                    if self._session_bed_enter_at is not None else "",
                "frame_elapsed_s": round(max(status.in_bed_frames, 0) / 5, 1),
                "P": int(status.has_person),
                "A": int(status.is_active),
                "BED": int(status.in_bed),
                "SS": status.sleep_state,
                "BV": int(status.breath_valid),
                "BR": status.breath_rate,
                "HR": self._latest_heart_rate,
                "HR_age_s": heart_age,
                "MI": status.motion_intensity,
                "motion_score": motion_score,
                "TE": int(status.turn_event),
                "TC": status.turn_count,
                "STC": status.sleep_turn_count,
                "MT": status.motion_points_total,
                "MB": status.motion_points_bed,
                "McT": status.micro_points_total,
                "McB": status.micro_points_bed,
                "Act": status.active_motion_points,
                "BVR": status.breath_valid_ratio,
                "RVR": status.breath_rate_output_ratio,
                "alerts": alert_text if alert_text.startswith("提醒") else "",
            }
        )

    def export_session_csv(self, show_message: bool = True) -> Path | None:
        if not self._session_records:
            if show_message:
                messagebox.showwarning("导出CSV", "当前还没有在床会话数据")
            return None
        if self._session_csv_path is None:
            current = self._session_bed_enter_at or datetime.now()
            self._session_csv_path = self.log_dir / (
                f"mrs6130_session_{current:%Y%m%d_%H%M%S}.csv"
            )
        try:
            path = write_session_csv(self._session_csv_path, self._session_records)
        except (OSError, ValueError) as exc:
            self._log_control(f"会话CSV导出失败: {exc}")
            if show_message:
                messagebox.showerror("导出CSV失败", str(exc))
            return None
        self._log_control(f"会话CSV: {path}")
        if show_message:
            messagebox.showinfo("导出CSV", f"已保存到：\n{path}")
        return path

    def _write_automatic_session_report(
        self, status, heart_stats, sleep_quality, csv_path: Path | None
    ) -> Path | None:
        current = self._session_bed_enter_at or datetime.now()
        if self._session_report_path is None:
            self._session_report_path = self.log_dir / (
                f"mrs6130_report_{current:%Y%m%d_%H%M%S}.txt"
            )

        heart_average = (
            f"{heart_stats.average_bpm:.1f}次/分"
            if heart_stats.average_bpm is not None
            else "--"
        )
        heart_range = (
            f"{heart_stats.minimum_bpm}-{heart_stats.maximum_bpm}次/分"
            if heart_stats.minimum_bpm is not None
            else "--"
        )
        breath_average = (
            f"{status.breath_rate_avg}次/分" if status.breath_rate_avg > 0 else "--"
        )
        breath_range = (
            f"{status.breath_rate_min}-{status.breath_rate_max}次/分"
            if status.breath_rate_min > 0
            else "--"
        )
        if self._session_stream_gap_count:
            stream_integrity = (
                f"检测到{self._session_stream_gap_count}次断流，"
                f"累计约{self._session_stream_gap_seconds:.1f}秒"
            )
        else:
            stream_integrity = "完整，未检测到超过10秒的断流"

        if sleep_quality.available:
            quality_score = f"{sleep_quality.total_score}/100（{sleep_quality.grade}）"
            quality_components = (
                f"时长{sleep_quality.duration_score}/25，"
                f"入睡{sleep_quality.onset_score}/10，"
                f"连续性{sleep_quality.continuity_score}/25，"
                f"体动{sleep_quality.motion_score}/20，"
                f"呼吸稳定{sleep_quality.breath_score}/20"
            )
        else:
            quality_score = "未评分"
            quality_components = "--"

        timing = session_timing(self._session_bed_enter_at, self._session_bed_exit_at,
                                self._latest_sleep_status_at, status.in_bed_frames)
        if timing.mismatch:
            quality_score = "未评分"
            quality_components = "--"
        frame_note = "（帧计时参考）" if timing.mismatch else ""
        values = {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "source_log": str(self.log_file_path),
            "session_csv": str(csv_path) if csv_path is not None else "--",
            "bed_enter_at": format_clock_time(self._session_bed_enter_at),
            "estimated_sleep_onset_at": format_clock_time(self._session_first_sleep_at),
            "sleep_confirmed_at": format_clock_time(self._session_sleep_confirmed_at),
            "last_wake_at": format_clock_time(self._session_last_sleep_exit_at),
            "bed_exit_at": format_clock_time(self._session_bed_exit_at),
            "in_bed_duration": format_seconds(timing.seconds) if timing.seconds is not None else "待核对",
            "active_duration": f"{format_frames(status.active_frames)} ({status.active_ratio}%){frame_note}",
            "quiet_duration": f"{format_frames(status.quiet_frames)} ({status.quiet_ratio}%){frame_note}",
            "likely_sleep_duration": (
                f"{format_frames(status.likely_sleep_frames)} ({status.likely_sleep_ratio}%){frame_note}"
            ),
            "sleep_quality_score": quality_score,
            "sleep_quality_components": quality_components,
            "sleep_quality_confidence": (
                "计时异常，待核对" if timing.mismatch else
                f"{sleep_quality.confidence_label} {sleep_quality.confidence_percent}%"
            ),
            "sleep_quality_note": "帧计时与时间戳不符，暂停评分" if timing.mismatch else sleep_quality.note,
            "timing_notice": timing.notice,
            "sleep_segments": status.sleep_segment_count,
            "sleep_interruptions": status.sleep_interruption_count,
            "turns": f"{status.sleep_turn_count}次",
            "breath_valid_ratio": f"{status.breath_valid_ratio}%",
            "breath_output_ratio": f"{status.breath_rate_output_ratio}%",
            "breath_summary": f"均值{breath_average}，范围{breath_range}",
            "heart_coverage": (
                f"{heart_stats.coverage_percent}% "
                f"({heart_stats.valid_count}/{heart_stats.attempts})"
            ),
            "heart_summary": f"均值{heart_average}，范围{heart_range}",
            "stream_integrity": stream_integrity,
            "session_notice": session_duration_notice(status.in_bed_frames),
        }
        try:
            path = write_session_report(self._session_report_path, values)
        except OSError as exc:
            self._log_control(f"自动报告生成失败: {exc}")
            self.status_vars["session_report"].set("生成失败")
            return None
        self.status_vars["session_report"].set(path.name)
        self.status_vars["sleep_quality"].set(
            "未评分 | 计时异常，待核对" if timing.mismatch else quality_score
            if sleep_quality.available and not timing.mismatch
            else f"未评分 | 可信度{sleep_quality.confidence_percent}%"
        )
        self._log_control(f"自动测试报告: {path}")
        return path

    def _update_session_event_times(self, status, current: datetime) -> None:
        if status.in_bed and not self._last_status_in_bed:
            self._session_bed_enter_at = current
            self._session_first_sleep_at = None
            self._session_sleep_confirmed_at = None
            self._session_last_sleep_exit_at = None
            self._session_bed_exit_at = None

        self._sleep_onset_tracker.update(
            current.timestamp(), status.in_bed, status.sleep_state
        )
        if (
            self._session_first_sleep_at is None
            and self._sleep_onset_tracker.estimated_onset_at is not None
        ):
            self._session_first_sleep_at = datetime.fromtimestamp(
                self._sleep_onset_tracker.estimated_onset_at
            )
            self._session_sleep_confirmed_at = datetime.fromtimestamp(
                self._sleep_onset_tracker.confirmed_at
                or self._sleep_onset_tracker.estimated_onset_at
            )

        if self._last_status_sleep_state == 3 and status.sleep_state != 3:
            self._session_last_sleep_exit_at = current

        if not status.in_bed and self._last_status_in_bed:
            self._session_bed_exit_at = current

        self._last_status_in_bed = status.in_bed
        self._last_status_sleep_state = status.sleep_state
        self.status_vars["event_times"].set(
            f"入床 {format_clock_time(self._session_bed_enter_at)} | "
            f"估入睡 {format_clock_time(self._session_first_sleep_at)} | "
            f"确认 {format_clock_time(self._session_sleep_confirmed_at)}\n"
            f"醒来 {format_clock_time(self._session_last_sleep_exit_at)} | "
            f"离床 {format_clock_time(self._session_bed_exit_at)}"
        )

    def _update_sleep_status(self, line: str) -> None:
        status = parse_sleep_line(line)
        if status is None:
            return
        self._mark_radar_data()
        current_epoch = self._wall_time()
        current = datetime.fromtimestamp(current_epoch)
        self._latest_sleep_status = status
        self._latest_sleep_status_at = current_epoch
        if status.in_bed and not self._last_status_in_bed:
            self._reset_session_metrics(status.bed_exit_count)
        self.latest_data_time_var.set(f"最新数据 {current:%H:%M:%S}")
        self._update_session_event_times(status, current)
        self.status_vars["person"].set("有人" if status.has_person else "无人")
        self.status_vars["active"].set("在动" if status.is_active else "安静")
        self.status_vars["bed"].set("在床" if status.in_bed else "离床")
        if not status.breath_valid:
            breath_text = "无效"
        elif status.breath_period_frames <= 0:
            breath_text = "估计中"
        else:
            breath_text = "有效"
        breath_state_text = {
            0: "暂无分类",
            1: "偏慢",
            2: "常见区间",
            3: "偏快",
        }.get(status.breath_state, f"未知{status.breath_state}")
        if status.breath_state > 0:
            breath_text = f"{breath_text}·{breath_state_text}"
        self.status_vars["breath"].set(breath_text)
        self.status_vars["breath_rate"].set(str(status.breath_rate) if status.breath_rate > 0 else "--")
        if status.breath_rate > 0:
            self._latest_breath_rate = status.breath_rate
            if status.in_bed:
                self._session_breath_rates.append(status.breath_rate)
        if not status.in_bed:
            self._latest_breath_rate = 0
            self._latest_heart_rate = 0
            self._latest_heart_rate_at = None
            self.heart_rate_estimator.reset()
            self.phase_waveform.pause("已离床，等待HRRAW数据")
            self._request_phase_waveform_redraw()
            self.status_vars["heart_rate"].set("等待安静数据")
        elif status.is_active:
            self.phase_waveform.pause("动作干扰，波形已分段")
            self._request_phase_waveform_redraw()
        sleep_state_text = {
            0: "离床",
            1: "在床活动",
            2: "在床安静",
            3: "疑似入睡",
        }.get(status.sleep_state, f"未知{status.sleep_state}")
        self.status_vars["sleep_state"].set(sleep_state_text)
        self.status_vars["motion"].set(f"{status.motion_points_total}/{status.motion_points_bed}")
        self.status_vars["micro"].set(f"{status.micro_points_total}/{status.micro_points_bed}")
        self.status_vars["active_points"].set(str(status.active_motion_points))
        motion_level_text = {
            0: "安静",
            1: "轻微",
            2: "明显",
            3: "大动作",
        }.get(status.motion_intensity, str(status.motion_intensity))
        motion_score = calculate_motion_score(
            status.motion_intensity, status.active_motion_points
        )
        self.status_vars["motion_level"].set(
            f"{motion_level_text} | {motion_score}/100"
        )
        self.status_vars["turn"].set(f"睡眠中累计 {status.sleep_turn_count}")
        self.status_vars["session"].set(
            f"入{status.bed_enter_count}/离{status.bed_exit_count}  "
            f"床{format_frames_short(status.in_bed_frames)}  离{format_frames_short(status.out_bed_frames)}"
        )
        self.status_vars["state_duration"].set(
            f"动 {format_frames_short(status.active_frames)} / 静 {format_frames_short(status.quiet_frames)} / "
            f"睡 {format_frames_short(status.likely_sleep_frames)}"
        )
        self.status_vars["state_ratio"].set(
            f"动 {status.active_ratio}% / 静 {status.quiet_ratio}% / 睡 {status.likely_sleep_ratio}%"
        )
        self.status_vars["longest_quiet"].set(format_frames_short(status.longest_quiet_frames))
        onset_text = (
            format_frames_short(status.sleep_onset_frames)
            if status.sleep_onset_frames > 0
            else "--"
        )
        longest_sleep_text = (
            format_frames_short(status.longest_likely_sleep_frames)
            if status.longest_likely_sleep_frames > 0
            else "--"
        )
        self.status_vars["sleep_process"].set(
            f"入床→确认 {onset_text} | {status.sleep_segment_count}段 | "
            f"中断 {status.sleep_interruption_count} | 最长 {longest_sleep_text}"
        )
        if status.in_bed:
            recorded_hours = status.in_bed_frames / (5 * 3600)
            self.status_vars["sleep_quality"].set(
                f"待离床评分 | 已记录 {recorded_hours:.1f}/4.0小时"
            )
        self.status_vars["streak"].set(
            f"P {status.person_present_streak}/{status.person_absent_streak}  "
            f"B {status.bed_present_streak}/{status.bed_absent_streak}  "
            f"S {status.sleep_quiet_streak}/{status.sleep_breath_streak}"
        )
        self.status_vars["breath_debug"].set(
            f"Bsig={status.breath_signal}  Bq={status.breath_quality}  Bper={status.breath_period_frames}  "
            f"Brc={status.breath_rate_candidate}  Brr={status.breath_rate_repeat_count}  Brs={status.breath_rate_stable}"
        )
        self.status_vars["breath_quality"].set(
            f"bin {status.breath_target_bin} / Bpq {status.breath_phase_quality} / Bq {status.breath_quality}"
        )
        self.status_vars["breath_period"].set(
            f"Bph {status.breath_phase_mrad} / Bpd {status.breath_phase_delta_mrad} / "
            f"{status.breath_period_frames}帧"
            if status.breath_period_frames > 0
            else f"Bph {status.breath_phase_mrad} / Bpd {status.breath_phase_delta_mrad}"
        )
        self.status_vars["breath_candidate"].set(
            f"Brc {status.breath_rate_candidate} / Brs {status.breath_rate_stable} / amp {status.breath_phase_amp}"
        )
        self.status_vars["breath_summary"].set(
            f"{breath_state_text} | 信号{status.breath_valid_ratio}% | "
            f"数值{status.breath_rate_output_ratio}% | "
            f"均{status.breath_rate_avg if status.breath_rate_avg > 0 else '--'} | "
            f"{status.breath_rate_min if status.breath_rate_min > 0 else '--'}-"
            f"{status.breath_rate_max if status.breath_rate_max > 0 else '--'}"
        )
        self._record_sleep_history(status, current_epoch)
        self._update_ten_minute_summary(
            status,
            timestamp=current_epoch,
            log_if_due=True,
        )
        alert_text = self._update_monitoring_alert(status, current_epoch)
        self._record_session_row(status, current_epoch, motion_score, alert_text)

        # Durable monitoring record: BED transitions never clear this file.
        heart_age = max(current_epoch - self._latest_heart_rate_at, 0.0) if self._latest_heart_rate_at is not None else None
        try:
            if not self._night_recording and self._allow_passive_recording:
                self._start_night_recording(current_epoch)
                self._monitoring_active = True
                self._monitoring_started_at = self._monotonic()
            if self._night_recording:
                self.night_recorder.add_status(status, current_epoch,
                    heart_rate=self._latest_heart_rate, heart_age_s=heart_age)
        except OSError as exc:
            self._recording_error = f"连续CSV保存失败: {exc}"
            self._log_control(f"连续CSV保存失败，原始TXT继续记录: {exc}")
            self.status_vars["session_report"].set(f"连续CSV保存失败: {exc}")
        self.dashboard.update_status(status, current_epoch,
            heart_rate=self._latest_heart_rate, heart_age_s=heart_age)

        if status.session_end and status.bed_exit_count != self._last_session_summary_exit_count:
            self._last_session_summary_exit_count = status.bed_exit_count
            if not should_auto_export_session(
                status.in_bed_frames,
                minimum_frames=MIN_SESSION_SUMMARY_FRAMES,
            ):
                self.status_vars["session_report"].set("会话不足30秒，未保存")
                self._log_control(
                    f"忽略短会话: 在床{format_frames(status.in_bed_frames)}，未生成CSV和报告"
                )
                return
            csv_path = self.export_session_csv(show_message=False)
            heart_stats = calculate_heart_session_stats(
                self._session_heart_attempts, self._session_heart_values
            )
            sleep_quality = self._calculate_session_sleep_quality(status)
            self._write_automatic_session_report(
                status, heart_stats, sleep_quality, csv_path
            )
            heart_average = (
                f"{heart_stats.average_bpm:.1f}" if heart_stats.average_bpm is not None else "--"
            )
            heart_range = (
                f"{heart_stats.minimum_bpm}-{heart_stats.maximum_bpm}"
                if heart_stats.minimum_bpm is not None
                else "--"
            )
            self._log_control(
                "会话总结: "
                f"在床{format_frames(status.in_bed_frames)}，"
                f"活动{format_frames(status.active_frames)}({status.active_ratio}%)，"
                f"安静{format_frames(status.quiet_frames)}({status.quiet_ratio}%)，"
                f"估计睡眠{format_frames(status.likely_sleep_frames)}({status.likely_sleep_ratio}%)，"
                f"最长连续安静{format_frames(status.longest_quiet_frames)}，"
                f"固件睡眠确认延迟{format_frames(status.sleep_onset_frames) if status.sleep_onset_frames > 0 else '未检测到'}，"
                f"估计睡眠{status.sleep_segment_count}段，"
                f"最长连续估计睡眠{format_frames(status.longest_likely_sleep_frames)}，"
                f"睡眠中断{status.sleep_interruption_count}次，"
                f"睡眠中翻身{status.sleep_turn_count}次，"
                f"入床时间{format_clock_time(self._session_bed_enter_at)}，"
                f"估计入睡{format_clock_time(self._session_first_sleep_at)}，"
                f"睡眠确认{format_clock_time(self._session_sleep_confirmed_at)}，"
                f"最后醒来{format_clock_time(self._session_last_sleep_exit_at)}，"
                f"离床时间{format_clock_time(self._session_bed_exit_at)}，"
                f"呼吸信号有效率{status.breath_valid_ratio}%，"
                f"呼吸率输出覆盖率{status.breath_rate_output_ratio}%，"
                f"呼吸率均值{status.breath_rate_avg if status.breath_rate_avg > 0 else '--'}，"
                f"范围{status.breath_rate_min if status.breath_rate_min > 0 else '--'}-"
                f"{status.breath_rate_max if status.breath_rate_max > 0 else '--'}，"
                f"心率输出覆盖率{heart_stats.coverage_percent}%，"
                f"心率均值{heart_average}，"
                f"心率范围{heart_range}，"
                f"睡眠评分{sleep_quality.total_score if sleep_quality.available else '未生成'}，"
                f"评分可信度{sleep_quality.confidence_percent}%，"
                f"会话提示{session_duration_notice(status.in_bed_frames)}"
            )

    def _record_sleep_history(self, status, timestamp: float | None = None) -> None:
        now = self._wall_time() if timestamp is None else timestamp
        self.sleep_history.append(
            (
                now,
                1 if status.has_person else 0,
                1 if status.in_bed else 0,
                1 if status.is_active else 0,
                status.sleep_state,
                status.breath_rate,
                status.sleep_turn_count,
                status.motion_intensity,
            )
        )
        cutoff = now - self._sleep_history_window_s
        while self.sleep_history and self.sleep_history[0][0] < cutoff:
            self.sleep_history.popleft()
        self._draw_sleep_trend()

    def _draw_sleep_trend(self) -> None:
        if not hasattr(self, "sleep_trend_canvas"):
            return

        canvas = self.sleep_trend_canvas
        canvas.delete("all")
        width = max(canvas.winfo_width(), 1)
        height = max(canvas.winfo_height(), 360)
        left = 54
        right = max(width - 14, left + 1)
        canvas.create_rectangle(0, 0, width, height, fill="#ffffff", outline="")

        window_seconds = TREND_WINDOWS.get(self.trend_window_var.get(), 30 * 60)
        latest_times = []
        if self.sleep_history:
            latest_times.append(self.sleep_history[-1][0])
        if self.heart_history:
            latest_times.append(self.heart_history[-1][0])
        end_time = self._wall_time() if self._monitoring_active else (
            max(latest_times) if latest_times else self._wall_time()
        )
        start_time = end_time - window_seconds
        sleep_rows = [item for item in self.sleep_history if item[0] >= start_time]
        heart_rows = [item for item in self.heart_history if item[0] >= start_time]
        breath_rows = [(item[0], item[5]) for item in sleep_rows]
        valid_heart = [float(value) for _timestamp, value in heart_rows if value > 0]
        valid_breath = [float(value) for _timestamp, value in breath_rows if value > 0]

        def axis_bounds(values: list[float], default: tuple[float, float]) -> tuple[float, float]:
            if not values:
                return default
            lower = math.floor((min(values) - 4.0) / 5.0) * 5.0
            upper = math.ceil((max(values) + 4.0) / 5.0) * 5.0
            if upper - lower < 20.0:
                middle = (upper + lower) / 2.0
                lower = middle - 10.0
                upper = middle + 10.0
            return lower, upper

        heart_min, heart_max = axis_bounds(valid_heart, (45.0, 85.0))
        breath_min, breath_max = axis_bounds(valid_breath, (8.0, 28.0))
        heart_top, heart_bottom = 24, 112
        breath_top, breath_bottom = 138, 226

        def y_coord(value: float, low: float, high: float, top: float, bottom: float) -> float:
            clamped = max(low, min(high, value))
            ratio = (clamped - low) / max(high - low, 1.0)
            return bottom - ratio * (bottom - top)

        def draw_axis(
            label: str,
            color: str,
            low: float,
            high: float,
            top: float,
            bottom: float,
        ) -> None:
            canvas.create_text(
                left,
                top - 7,
                text=label,
                anchor="sw",
                fill=color,
                font=("Microsoft YaHei UI", 9, "bold"),
            )
            for tick_index in range(5):
                ratio = tick_index / 4
                value = high - ratio * (high - low)
                y_position = top + ratio * (bottom - top)
                canvas.create_line(left, y_position, right, y_position, fill="#edf2f7")
                canvas.create_text(
                    left - 7,
                    y_position,
                    text=str(int(round(value))),
                    anchor="e",
                    fill="#64748b",
                    font=("Consolas", 8),
                )

        draw_axis("心率 次/分", "#2563eb", heart_min, heart_max, heart_top, heart_bottom)
        draw_axis("呼吸 次/分", "#ea580c", breath_min, breath_max, breath_top, breath_bottom)

        rail_rows = (
            ("P", 246, "#16a34a", 1),
            ("BED", 258, "#2563eb", 2),
            ("A", 270, "#dc2626", 3),
        )
        canvas.create_text(
            left,
            236,
            text="状态",
            anchor="sw",
            fill="#475569",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        for label, y_position, _color, _field_index in rail_rows:
            canvas.create_text(
                left - 7,
                y_position,
                text=label,
                anchor="e",
                fill="#64748b",
                font=("Consolas", 8),
            )
            canvas.create_line(left, y_position, right, y_position, fill="#edf2f7")

        state_y = {3: 286, 2: 302, 1: 318, 0: 334}
        state_color = {3: "#2563eb", 2: "#16a34a", 1: "#dc2626", 0: "#94a3b8"}
        for state, label in ((3, "睡"), (2, "静"), (1, "动"), (0, "离")):
            y_position = state_y[state]
            canvas.create_text(
                left - 7,
                y_position,
                text=label,
                anchor="e",
                fill="#64748b",
                font=("Microsoft YaHei UI", 8),
            )
            canvas.create_line(left, y_position, right, y_position, fill="#f1f5f9")

        for index in range(5):
            ratio = index / 4
            timestamp = start_time + ratio * window_seconds
            x_position = left + ratio * (right - left)
            anchor = "sw" if index == 0 else ("se" if index == 4 else "s")
            canvas.create_line(x_position, heart_top, x_position, state_y[0], fill="#f8fafc")
            canvas.create_text(
                x_position,
                height - 5,
                text=datetime.fromtimestamp(timestamp).strftime("%H:%M"),
                anchor=anchor,
                fill="#64748b",
                font=("Consolas", 8),
            )

        def x_coord(timestamp: float) -> float:
            ratio = (timestamp - start_time) / window_seconds
            return left + max(0.0, min(1.0, ratio)) * (right - left)

        def draw_series(
            samples,
            *,
            color: str,
            low: float,
            high: float,
            top: float,
            bottom: float,
            max_gap_seconds: float,
        ) -> None:
            segments = split_vital_segments(samples, max_gap_seconds=max_gap_seconds)
            for segment in segments:
                coordinates = []
                for timestamp, value in segment:
                    coordinates.extend((x_coord(timestamp), y_coord(value, low, high, top, bottom)))
                if len(segment) >= 2:
                    canvas.create_line(*coordinates, fill=color, width=2)
                if segment:
                    x_position, y_position = coordinates[-2:]
                    canvas.create_oval(
                        x_position - 2.5,
                        y_position - 2.5,
                        x_position + 2.5,
                        y_position + 2.5,
                        fill=color,
                        outline="",
                    )

        draw_series(
            heart_rows,
            color="#2563eb",
            low=heart_min,
            high=heart_max,
            top=heart_top,
            bottom=heart_bottom,
            max_gap_seconds=65.0,
        )
        draw_series(
            breath_rows,
            color="#ea580c",
            low=breath_min,
            high=breath_max,
            top=breath_top,
            bottom=breath_bottom,
            max_gap_seconds=8.0,
        )

        for previous, current in zip(sleep_rows, sleep_rows[1:]):
            previous_x = x_coord(previous[0])
            current_x = x_coord(current[0])
            for _label, y_position, color, field_index in rail_rows:
                if current[field_index]:
                    canvas.create_line(
                        previous_x,
                        y_position,
                        current_x,
                        y_position,
                        fill=color,
                        width=3,
                    )

            previous_state = previous[4] if previous[4] in state_y else 0
            current_state = current[4] if current[4] in state_y else 0
            canvas.create_line(
                previous_x,
                state_y[previous_state],
                current_x,
                state_y[current_state],
                fill=state_color[current_state],
                width=2,
            )

        if len(sleep_rows) < 2:
            canvas.create_text(
                (left + right) / 2,
                (state_y[3] + state_y[0]) / 2,
                text="等待状态数据",
                fill="#94a3b8",
                font=("Microsoft YaHei UI", 9),
            )

        if not valid_heart:
            canvas.create_text(
                (left + right) / 2,
                (heart_top + heart_bottom) / 2,
                text="等待有效心率",
                fill="#94a3b8",
                font=("Microsoft YaHei UI", 9),
            )
        if not valid_breath:
            canvas.create_text(
                (left + right) / 2,
                (breath_top + breath_bottom) / 2,
                text="等待有效呼吸率",
                fill="#94a3b8",
                font=("Microsoft YaHei UI", 9),
            )

        latest_heart = (
            int(heart_rows[-1][1])
            if heart_rows and (not self._monitoring_active or end_time - heart_rows[-1][0] <= 120.0)
            else 0
        )
        recent_breath = [
            (timestamp, value)
            for timestamp, value in breath_rows
            if value > 0 and (not self._monitoring_active or end_time - timestamp <= 10.0)
        ]
        latest_breath = int(recent_breath[-1][1]) if recent_breath else 0
        self.vital_trend_summary_var.set(
            f"HR {latest_heart if latest_heart else '--'} | "
            f"BR {latest_breath if latest_breath else '--'}"
        )

    def _change_phase_antenna(self, _event: tk.Event | None = None) -> None:
        self.phase_waveform.set_antenna(PHASE_ANTENNAS.get(self.phase_antenna_var.get()))
        self._phase_view_end_timestamp = None
        self.phase_follow_latest_var.set(True)
        self._request_phase_waveform_redraw()

    def _clear_phase_waveform(self) -> None:
        self.phase_waveform.clear()
        self._phase_view_end_timestamp = None
        self.phase_follow_latest_var.set(True)
        self._set_phase_history_position(1000.0)
        self._request_phase_waveform_redraw()

    def _change_phase_window(self, _event: tk.Event | None = None) -> None:
        self._request_phase_waveform_redraw()

    def _toggle_phase_follow_latest(self) -> None:
        bounds = self.phase_waveform.history_bounds()
        if self.phase_follow_latest_var.get():
            self._phase_view_end_timestamp = None
            self._set_phase_history_position(1000.0)
        elif bounds is not None:
            self._phase_view_end_timestamp = bounds[1]
        self._request_phase_waveform_redraw()

    def _change_phase_history_position(self, value: str) -> None:
        if self._phase_history_scale_updating:
            return
        bounds = self.phase_waveform.history_bounds()
        if bounds is None:
            return
        window_seconds = PHASE_WINDOWS.get(self.phase_window_var.get(), 5 * 60)
        earliest, latest = bounds
        minimum_end = min(earliest + window_seconds, latest)
        ratio = max(0.0, min(float(value) / 1000.0, 1.0))
        if latest <= minimum_end or ratio >= 0.999:
            self._phase_view_end_timestamp = None
            self.phase_follow_latest_var.set(True)
            self._set_phase_history_position(1000.0)
        else:
            self._phase_view_end_timestamp = minimum_end + ratio * (latest - minimum_end)
            self.phase_follow_latest_var.set(False)
        self._request_phase_waveform_redraw()

    def _set_phase_history_position(self, value: float) -> None:
        self._phase_history_scale_updating = True
        try:
            self.phase_history_position_var.set(value)
        finally:
            self._phase_history_scale_updating = False

    def _phase_view_end(self, window_seconds: float) -> float | None:
        bounds = self.phase_waveform.history_bounds()
        if bounds is None or self.phase_follow_latest_var.get():
            return None
        earliest, latest = bounds
        minimum_end = min(earliest + window_seconds, latest)
        current = self._phase_view_end_timestamp
        return max(minimum_end, min(current if current is not None else latest, latest))

    def _update_phase_history_position(self, window_seconds: float, view_end: float) -> None:
        bounds = self.phase_waveform.history_bounds()
        if bounds is None:
            self._set_phase_history_position(1000.0)
            return
        earliest, latest = bounds
        minimum_end = min(earliest + window_seconds, latest)
        if latest <= minimum_end or self.phase_follow_latest_var.get():
            self._set_phase_history_position(1000.0)
            return
        ratio = (view_end - minimum_end) / (latest - minimum_end)
        self._set_phase_history_position(max(0.0, min(ratio, 1.0)) * 1000.0)

    @staticmethod
    def _decimate_phase_points(points, maximum: int):
        if len(points) <= maximum:
            return points
        stride = max(2, int(math.ceil(len(points) / maximum)))
        selected = []
        for index, point in enumerate(points):
            previous = points[index - 1] if index > 0 else None
            following = points[index + 1] if index + 1 < len(points) else None
            segment_edge = (
                previous is None
                or previous.segment != point.segment
                or following is None
                or following.segment != point.segment
            )
            if segment_edge or index % stride == 0:
                selected.append(point)
        return selected

    def _on_trend_tab_changed(self, _event: tk.Event | None = None) -> None:
        if self._phase_waveform_tab_visible():
            self._request_phase_waveform_redraw()

    def _phase_waveform_tab_visible(self) -> bool:
        if not hasattr(self, "trend_notebook") or not hasattr(self, "phase_tab"):
            return False
        return self.trend_notebook.select() == str(self.phase_tab)

    def _request_phase_waveform_redraw(self) -> None:
        self._phase_waveform_dirty = True

    def _refresh_phase_waveform_if_needed(self) -> None:
        if self._phase_waveform_dirty and self._phase_waveform_tab_visible():
            self._phase_waveform_dirty = False
            self._draw_phase_waveform()
        self.after(PHASE_REDRAW_INTERVAL_MS, self._refresh_phase_waveform_if_needed)

    def _draw_phase_waveform(self) -> None:
        if not hasattr(self, "phase_waveform_canvas"):
            return

        canvas = self.phase_waveform_canvas
        canvas.delete("all")
        width = max(canvas.winfo_width(), 1)
        height = max(canvas.winfo_height(), 400)
        left = 64
        right = max(width - 14, left + 1)
        window_seconds = PHASE_WINDOWS.get(self.phase_window_var.get(), 5 * 60)
        requested_end = self._phase_view_end(window_seconds)
        snapshot = self.phase_waveform.snapshot(window_seconds, requested_end)
        all_points = list(snapshot.points)
        points = self._decimate_phase_points(all_points, max(int(width * 2), 1200))
        bounds = self.phase_waveform.history_bounds()
        view_end = requested_end if requested_end is not None else (bounds[1] if bounds else 0.0)
        self._update_phase_history_position(window_seconds, view_end)
        canvas.create_rectangle(0, 0, width, height, fill="#ffffff", outline="")

        if snapshot.latest_bin is None:
            self.phase_summary_var.set(snapshot.status)
        else:
            history_minutes = (bounds[1] - bounds[0]) / 60.0 if bounds else 0.0
            if requested_end is None:
                view_text = "实时"
            else:
                minutes_ago = max((bounds[1] - requested_end) / 60.0, 0.0) if bounds else 0.0
                view_text = f"历史 {minutes_ago:.1f}分钟前"
            self.phase_summary_var.set(
                f"bin {snapshot.latest_bin} | ant {snapshot.latest_antenna} | "
                f"{snapshot.sample_rate_hz:.1f}Hz | 连续 {snapshot.segment_duration_s:.1f}s | "
                f"已存 {history_minutes:.1f}分钟 | {view_text} | {snapshot.status}"
            )

        if not points:
            canvas.create_text(
                width / 2,
                height / 2,
                text=snapshot.status,
                fill="#94a3b8",
                font=("Microsoft YaHei UI", 11),
            )
            return

        plot_rows = (
            ("IQ原始值", 22, 88),
            ("相位 rad", 112, 178),
            ("呼吸分量", 202, 268),
            ("心跳分量", 292, 358),
        )
        iq_values = [value for point in all_points for value in (point.real, point.imag)]
        phase_values = [
            value
            for point in all_points
            for value in (point.raw_phase, point.detrended_phase)
        ]
        breath_values = [point.breath_wave for point in all_points]
        heart_values = [point.heart_wave for point in all_points]

        def symmetric_bounds(values: list[float], minimum: float) -> tuple[float, float]:
            peak = max((abs(value) for value in values), default=0.0)
            bound = max(minimum, peak * 1.1)
            return -bound, bound

        axis_bounds = (
            symmetric_bounds(iq_values, 100.0),
            symmetric_bounds(phase_values, math.pi + 0.15),
            symmetric_bounds(breath_values, 0.05),
            symmetric_bounds(heart_values, 0.02),
        )

        for (label, top, bottom), (low, high) in zip(plot_rows, axis_bounds):
            canvas.create_text(
                left,
                top - 5,
                text=label,
                anchor="sw",
                fill="#475569",
                font=("Microsoft YaHei UI", 9, "bold"),
            )
            zero_y = bottom - (0.0 - low) / max(high - low, 1e-9) * (bottom - top)
            canvas.create_line(left, top, right, top, fill="#eef2f6")
            canvas.create_line(left, zero_y, right, zero_y, fill="#d8dee7")
            canvas.create_line(left, bottom, right, bottom, fill="#eef2f6")
            number_format = ".0f" if label == "IQ原始值" else ".2f"
            canvas.create_text(
                left - 7,
                top,
                text=format(high, number_format),
                anchor="e",
                fill="#64748b",
                font=("Consolas", 8),
            )
            canvas.create_text(
                left - 7,
                bottom,
                text=format(low, number_format),
                anchor="e",
                fill="#64748b",
                font=("Consolas", 8),
            )

        end_time = view_end
        start_time = end_time - window_seconds

        def x_coord(timestamp: float) -> float:
            ratio = (timestamp - start_time) / max(float(window_seconds), 1.0)
            return left + max(0.0, min(1.0, ratio)) * (right - left)

        def y_coord(value: float, low: float, high: float, top: float, bottom: float) -> float:
            ratio = (value - low) / max(high - low, 1e-9)
            return bottom - max(0.0, min(1.0, ratio)) * (bottom - top)

        for tick_index in range(5):
            ratio = tick_index / 4
            x_position = left + ratio * (right - left)
            seconds = int(round(-window_seconds + ratio * window_seconds))
            canvas.create_line(x_position, plot_rows[0][1], x_position, plot_rows[-1][2], fill="#f5f7fa")
            canvas.create_text(
                x_position,
                height - 8,
                text=(
                    f"{seconds // 60}m"
                    if seconds and window_seconds >= 5 * 60
                    else (f"{seconds}s" if seconds else ("现在" if requested_end is None else "窗口末端"))
                ),
                anchor="s",
                fill="#64748b",
                font=("Consolas", 8),
            )

        def draw_series(
            extractor,
            *,
            color: str,
            axis_index: int,
            width_px: float = 1.6,
            dash: tuple[int, int] | None = None,
        ) -> None:
            top = plot_rows[axis_index][1]
            bottom = plot_rows[axis_index][2]
            low, high = axis_bounds[axis_index]
            coordinates: list[float] = []
            previous_segment: int | None = None
            previous_time: float | None = None

            def flush() -> None:
                if len(coordinates) >= 4:
                    canvas.create_line(
                        *coordinates,
                        fill=color,
                        width=width_px,
                        smooth=False,
                        dash=dash,
                    )
                coordinates.clear()

            for point in points:
                if (
                    previous_segment is not None
                    and (
                        point.segment != previous_segment
                        or (previous_time is not None and point.timestamp - previous_time > 1.0)
                    )
                ):
                    flush()
                coordinates.extend(
                    (
                        x_coord(point.timestamp),
                        y_coord(float(extractor(point)), low, high, top, bottom),
                    )
                )
                previous_segment = point.segment
                previous_time = point.timestamp
            flush()

        draw_series(lambda point: point.real, color="#2563eb", axis_index=0)
        draw_series(lambda point: point.imag, color="#ea580c", axis_index=0)
        draw_series(
            lambda point: point.raw_phase,
            color="#94a3b8",
            axis_index=1,
            width_px=1.0,
        )
        draw_series(
            lambda point: point.detrended_phase,
            color="#0f766e",
            axis_index=1,
            width_px=1.8,
        )
        draw_series(lambda point: point.breath_wave, color="#0891b2", axis_index=2)
        draw_series(lambda point: point.heart_wave, color="#c2414d", axis_index=3)

        legends = (
            (("I", "#2563eb"), ("Q", "#ea580c")),
            (("原始", "#94a3b8"), ("解缠绕去趋势", "#0f766e")),
            (("显示用呼吸波形", "#0891b2"),),
            (("显示用心跳波形", "#c2414d"),),
        )
        for row_index, items in enumerate(legends):
            legend_x = right
            legend_y = plot_rows[row_index][1] - 5
            for text, color in reversed(items):
                text_id = canvas.create_text(
                    legend_x,
                    legend_y,
                    text=text,
                    anchor="se",
                    fill=color,
                    font=("Microsoft YaHei UI", 8),
                )
                bounds = canvas.bbox(text_id)
                legend_x -= (bounds[2] - bounds[0]) + 12 if bounds else 45

    def _draw_points(self) -> None:
        if not hasattr(self, "canvas"):
            return
        canvas = self.canvas
        canvas.delete("all")
        width = max(canvas.winfo_width(), 1)
        height = max(canvas.winfo_height(), 1)
        margin = 44
        cx = width / 2
        cy = height - margin
        scale = min((width - 2 * margin) / 240, (height - 2 * margin) / 260)
        mode = self.display_mode_var.get()
        now = self._monotonic()
        self._trim_scene_points(now)

        canvas.create_rectangle(0, 0, width, height, fill="#ffffff", outline="")
        canvas.create_text(
            margin,
            18,
            text="俯视图: X横向 / Y距离",
            anchor="w",
            fill="#334155",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        canvas.create_line(margin, cy, width - margin, cy, fill="#cbd5e1", arrow="last")
        canvas.create_line(cx, cy, cx, margin, fill="#cbd5e1", arrow="last")
        canvas.create_text(cx, margin - 16, text="前方 +Y", anchor="center", fill="#334155", font=("Microsoft YaHei UI", 9))
        canvas.create_text(margin, cy + 16, text="左 -X", anchor="w", fill="#64748b", font=("Microsoft YaHei UI", 9))
        canvas.create_text(width - margin, cy + 16, text="右 +X", anchor="e", fill="#64748b", font=("Microsoft YaHei UI", 9))
        canvas.create_rectangle(cx - 20, cy - 8, cx + 20, cy + 8, fill="#111827", outline="")
        canvas.create_polygon(cx - 10, cy - 8, cx + 10, cy - 8, cx, cy - 20, fill="#111827", outline="")
        canvas.create_text(cx, cy + 24, text="雷达", anchor="center", fill="#111827", font=("Microsoft YaHei UI", 9, "bold"))
        if mode == DISPLAY_MODE_SCENE:
            canvas.create_oval(width - margin - 78, 14, width - margin - 68, 24, fill=SCENE_POINT_FILL, outline="")
            canvas.create_text(width - margin - 62, 19, text="背景点", anchor="w", fill="#475569", font=("Microsoft YaHei UI", 8))
        elif mode == DISPLAY_MODE_MIXED:
            canvas.create_oval(width - margin - 78, 14, width - margin - 68, 24, fill=SCENE_POINT_FILL, outline="")
            canvas.create_text(width - margin - 62, 19, text="背景点", anchor="w", fill="#475569", font=("Microsoft YaHei UI", 8))
            canvas.create_oval(width - margin - 78, 32, width - margin - 68, 42, fill=MOTION_POINT_FILL, outline="")
            canvas.create_text(width - margin - 62, 37, text="运动点", anchor="w", fill="#475569", font=("Microsoft YaHei UI", 8))
        else:
            canvas.create_oval(width - margin - 78, 14, width - margin - 68, 24, fill=MOTION_POINT_FILL, outline="")
            canvas.create_text(width - margin - 62, 19, text="运动点", anchor="w", fill="#475569", font=("Microsoft YaHei UI", 8))
        for y_cm in (50, 100, 150, 200):
            y = cy - y_cm * scale
            canvas.create_line(margin, y, width - margin, y, fill="#edf2f7")
            canvas.create_text(margin + 4, y - 8, text=f"{y_cm}cm", anchor="w", fill="#64748b", font=("Consolas", 8))

        if mode in (DISPLAY_MODE_SCENE, DISPLAY_MODE_MIXED):
            for _timestamp, point in self.scene_points:
                self._draw_xy_point(canvas, point, cx, cy, scale, SCENE_POINT_FILL, 2)

        motion_points = [point for point in self.latest_points if point.kind == "motion"]
        show_motion = mode in (DISPLAY_MODE_MOTION, DISPLAY_MODE_MIXED)
        if show_motion:
            for point in motion_points[-300:]:
                self._draw_xy_point(canvas, point, cx, cy, scale, MOTION_POINT_FILL, 4)

        scene_visible = mode in (DISPLAY_MODE_SCENE, DISPLAY_MODE_MIXED) and bool(self.scene_points)
        motion_visible = show_motion and bool(motion_points)
        if scene_visible or motion_visible:
            return

        waiting = "等待背景点" if mode == DISPLAY_MODE_SCENE else "等待运动点"
        canvas.create_text(cx, height / 2, text=waiting, fill="#64748b", font=("Microsoft YaHei UI", 12))

    def _draw_xy_point(
        self,
        canvas: tk.Canvas,
        point: Point,
        cx: float,
        cy: float,
        scale: float,
        fill: str,
        radius: int,
    ) -> None:
        if point.x_cm is None or point.y_cm is None:
            return
        x = cx + point.x_cm * scale
        y = cy - point.y_cm * scale
        canvas.create_oval(x - radius, y - radius, x + radius, y + radius, fill=fill, outline="")

    def _handle_pointcloud_packet(self, packet) -> None:
        now = self._wall_time()
        candidate = position_from_points(packet.points, now)
        current = self.dashboard.target
        # Explicit TARGET telemetry takes priority over parallel HIF clouds.
        current_is_cloud = current is not None and current.source == "点云聚类候选"
        if candidate is not None and (current is None or current_is_cloud or now - current.timestamp > 3):
            self.dashboard.set_target(candidate)
        elif candidate is None and current_is_cloud:
            self.dashboard.set_target(None)
        if not hasattr(self, "canvas"):
            return
        now = self._monotonic()
        if packet.points:
            self._remember_scene_points(packet.points, now)
            self.latest_points = packet.points
            self._last_pointcloud_at = now
            self._draw_points()
        elif self.latest_points:
            if now - self._last_pointcloud_at > self._pointcloud_hold_s:
                self.latest_points = []
                self._draw_points()
            return
        else:
            self._draw_points()
            return

        self._log_spi(f"数据HIF 0xC3 frame={packet.frame_index} points={len(packet.points)}")

    def _remember_scene_points(self, points: list[Point], timestamp: float) -> None:
        for point in points:
            if point.kind == "motion":
                continue
            if point.x_cm is None or point.y_cm is None:
                continue
            self.scene_points.append((timestamp, point))
        self._trim_scene_points(timestamp)

    def _trim_scene_points(self, now: float) -> None:
        cutoff = now - self._scene_hold_s
        while self.scene_points and self.scene_points[0][0] < cutoff:
            self.scene_points.popleft()

    def _expire_pointcloud_if_needed(self) -> None:
        if not hasattr(self, "canvas"):
            return
        self._trim_scene_points(self._monotonic())
        if not self.latest_points:
            return
        if self._monotonic() - self._last_pointcloud_at <= self._pointcloud_hold_s:
            return
        self.latest_points = []
        self._draw_points()

    def _log_control(self, line: str) -> None:
        self._write_session_log("CONTROL", line)
        self._append_log(self.control_log_lines, self.control_log_text, line)

    def _handle_heart_raw_line(self, line: str) -> None:
        self._mark_radar_data()
        self._heart_raw_sample_count += 1
        self._write_session_log("HRRAW", line)
        sample = (parse_heart_raw_line(line, self._monotonic()) if self._device_heart_source
                  else self.heart_rate_estimator.add_line(line, self._monotonic()))
        fields = {}
        for item in line.split()[1:]:
            if "=" not in item:
                continue
            key, value = item.split("=", 1)
            fields[key] = value
        valid_text = "有效" if fields.get("V") == "1" else "无效"
        sample_rate = fields.get("FS", "5")
        bin_count = fields.get("N", "1")
        self.status_vars["heart_raw"].set(
            f"{valid_text} | 约{sample_rate}Hz | 已存{self._heart_raw_sample_count}帧 | "
            f"bin {fields.get('BIN', '--')} x{bin_count} / ant {fields.get('ANT', '--')}"
        )
        if sample is None:
            return
        self.phase_waveform.add_sample(sample)
        self._request_phase_waveform_redraw()
        if self._device_heart_source:
            return  # Keep waveform/debug data; device alone computes HR.
        estimate = self.heart_rate_estimator.maybe_estimate(self._latest_breath_rate, sample.timestamp)
        if estimate is None:
            return
        self.dashboard.update_heart_display(estimate.bpm, self._wall_time(),
            fresh=not any(word in estimate.reason for word in ("保持", "确认中")))
        if sample.in_bed:
            self._record_heart_estimate(estimate.bpm, self._wall_time())
        if estimate.bpm is None:
            self.status_vars["heart_rate"].set(estimate.reason)
        else:
            if "确认中" in estimate.reason:
                prefix = "保持"
            elif estimate.harmonic_conflict:
                prefix = "保持" if "保持" in estimate.reason or "确认中" in estimate.reason else "谐波冲突候选"
            else:
                prefix = "候选" if estimate.quality == "低" else "估计"
            bin_text = "/".join(str(value) for value in estimate.target_bins)
            self.status_vars["heart_rate"].set(
                f"{prefix} {estimate.bpm} 次/分 · {estimate.quality} | "
                f"bin {bin_text} / {estimate.antenna_support}路"
            )
        self._write_session_log(
            "HR_EST",
            f"HR={estimate.bpm or 0} Q={estimate.quality} REASON={estimate.reason} "
            f"BIN={estimate.target_bin if estimate.target_bin is not None else -1} "
            f"BINS={','.join(str(value) for value in estimate.target_bins) or '-'} "
            f"SHARE={estimate.bin_share:.2f} ANT={estimate.antenna_support} "
            f"DUR={estimate.duration_s:.1f} BR={estimate.breath_rate} "
            f"H3={estimate.harmonic_bpm} HCON={1 if estimate.harmonic_conflict else 0} "
            f"HORD={estimate.harmonic_order}",
        )

    def _refresh_device_hold_label(self) -> None:
        self._refresh_home_heart_display()
        if self.__dict__.get("_device_show_store") is not None:
            return
        held = getattr(self, "_device_hold_display_bpm", None)
        if held is None:
            return
        now = self._wall_time()
        age = now-self._device_hold_epoch
        status = self._latest_sleep_status
        allowed = (self.control_serial.connection is not None and status is not None
                   and status.in_bed and not status.is_active and self._latest_sleep_status_at is not None
                   and 0 <= now-self._latest_sleep_status_at <= 5 and 0 <= age <= 45)
        if not allowed:
            self._device_hold_display_bpm = None
            self.status_vars["heart_rate"].set("等待新鲜心率；上次保持结果已清除")
            return
        self.status_vars["heart_rate"].set(
            f"上次估计 {held} 次/分（保持，{age:.1f}秒前；不计为新鲜心率）")

    def _handle_device_heart_line(self, line: str) -> None:
        self._log_control(f"控制收← {line}")
        estimate = parse_device_heart_line(line)
        if estimate is None:
            return
        packet_id = (estimate.generation, estimate.sequence, estimate.report_ms, estimate.state)
        previous_packet = self._device_heart_last_packet
        if previous_packet is not None:
            if packet_id == previous_packet:
                return
            previous_gen, previous_seq, previous_ms, _ = previous_packet
            if estimate.generation == previous_gen:
                if ((estimate.report_ms-previous_ms)&0xffffffff) > 0x7fffffff or ((estimate.sequence-previous_seq)&0xffffffff) > 0x7fffffff:
                    return
            elif ((estimate.generation-previous_gen)&0xffffffff) > 0x7fffffff:
                return  # Wait for a reboot banner/reconnect before rebinding an older generation.
            else:
                self._device_heart_confirm_id = None
                self._device_heart_confirm_epoch = None
                self.dashboard.update_heart_display(None, self._wall_time(), fresh=False)
        self._device_heart_last_packet = packet_id
        if not self._device_heart_source:
            self._device_heart_source = True
            self.heart_rate_estimator.reset()
        now = self._wall_time()
        status = self._latest_sleep_status
        status_fresh = self._latest_sleep_status_at is not None and 0 <= now-self._latest_sleep_status_at <= 5
        allowed = status is not None and status.in_bed and not status.is_active and status_fresh
        bpm = estimate.bpm if allowed else None
        confirm_id = (estimate.generation, estimate.confirm_ms)
        new_confirmation = bpm is not None and confirm_id != self._device_heart_confirm_id
        if new_confirmation:
            self._device_heart_confirm_id = confirm_id
            self._device_heart_confirm_epoch = now-estimate.age_ms/1000.0
        confirmed_at = self._device_heart_confirm_epoch if bpm is not None else None
        if confirmed_at is not None and now-confirmed_at > 10:
            bpm = None
            confirmed_at = None
        if bpm is None:
            self._latest_heart_rate = 0
            self._latest_heart_rate_at = None
        else:
            # Update current availability without counting a repeated progress
            # packet as an estimate or renewing the original confirmation.
            self._latest_heart_rate = bpm
            self._latest_heart_rate_at = confirmed_at
        new_result = previous_packet is None or (
            estimate.generation, estimate.sequence
        ) != (previous_packet[0], previous_packet[1])
        if status is not None and status.in_bed and new_result:
            self._record_heart_estimate(bpm, now, confirmed_at=confirmed_at)
        self.dashboard.update_heart_display(bpm, now, fresh=estimate.fresh and new_confirmation,
            confirmed_timestamp=confirmed_at)
        held = held_device_heart(estimate) if allowed else None
        held_age_s = None
        if held is not None:
            identity = (estimate.generation, estimate.confirm_ms)
            epoch = now-held[1]/1000.0
            if previous_packet is None or identity != getattr(self, "_device_hold_identity", None):
                self._device_hold_identity = identity
                self._device_hold_epoch = epoch
            else:
                self._device_hold_epoch = min(self._device_hold_epoch, epoch)
            held_age_s = max(0.0, now-self._device_hold_epoch)
            if held_age_s>45.0:
                held = None
        prefix = DEVICE_HEART_STATES[estimate.state]
        self._device_hold_display_bpm = held[0] if held is not None else None
        self.status_vars["heart_rate"].set(
            f"上次估计 {held[0]} 次/分（保持，{held_age_s:.1f}秒前；不计为新鲜心率）"
            if held is not None else f"{prefix} {bpm} 次/分 · {estimate.quality} | {estimate.reason}"
            if bpm is not None else f"{prefix} · {estimate.reason}")
        self._write_session_log("HR_EST", f"HR={bpm or 0} Q={estimate.quality} REASON={estimate.reason} "
            f"BIN={estimate.target_bin if estimate.target_bin is not None else -1} "
            f"SOURCE=DEVICE STATE={estimate.state} RAW={estimate.raw_bpm} AGE_MS={estimate.age_ms} "
            f"COST_MS={estimate.cost_ms} HEAP_FREE={estimate.heap_free} STACK_FREE={estimate.stack_free} DROP={estimate.dropped} "
            f"HOLD={held[0] if held else 0} HOLD_AGE_S={held_age_s if held else -1}")
        if self._night_recording and self.night_recorder.csv_path != self._device_heart_metadata_path:
            self.night_recorder.set_metadata("heart_source", "DEVICE_SAFEHR5_PC_PORT")
            self._device_heart_metadata_path = self.night_recorder.csv_path
        self._refresh_home_heart_display()

    def _handle_device_show_line(self, line: str) -> None:
        store = self.__dict__.get("_device_show_store")
        if store is None:
            store = self._device_show_store = DisplayStore()
        if not store.observe(line, self._monotonic()):
            return
        self._write_session_log("HRSHOW", line)
        self._refresh_home_heart_display()

    def _clear_home_heart_display(self) -> None:
        if self.__dict__.get("_device_show_store") is not None:
            self.dashboard.update_device_heart_value(None, 0, 0, False, self._wall_time())
        self._device_show_store = None

    def _refresh_home_heart_display(self) -> None:
        store = self.__dict__.get("_device_show_store")
        if store is None:
            return
        now = self._wall_time()
        status = self._latest_sleep_status
        available = (getattr(self, "_monitoring_active", False) and self.control_serial.connection is not None and status is not None and status.in_bed
                     and self._latest_sleep_status_at is not None and 0 <= now-self._latest_sleep_status_at <= 5)
        if not available:
            store.clear()
            self.dashboard.update_device_heart_value(None, 0, 0, False, now)
            self.status_vars["heart_rate"].set("等待当前在床数据，旧值已清除")
            return
        value = store.value(self._monotonic())
        if value is None:
            self.dashboard.update_device_heart_value(None, 0, 0, False, now)
            self.status_vars["heart_rate"].set("等待首个心率估计")
            return
        sample, age, held = value
        held = held or status.is_active
        label = "候选估计" if sample.kind == 2 else "估计"
        self.status_vars["heart_rate"].set(
            f"{label} {sample.bpm} 次/分 · {'保持' if held else '新值'} · {age:.1f}秒前")
        self.dashboard.update_device_heart_value(sample.bpm, age, sample.kind, held, now)

    def _log_spi(self, line: str) -> None:
        self._write_session_log("SPI", line)
        if hasattr(self, "spi_log_text"):
            self._append_log(self.spi_log_lines, self.spi_log_text, line)
        else:
            self.spi_log_lines.append(line)

    def _write_session_log(self, channel: str, line: str) -> None:
        if self._log_file is None:
            self._log_file = self._open_session_log_file()
            if self._log_file is None:
                return
        timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        try:
            self._log_file.write(f"[{timestamp}] {channel} {line}\n")
        except OSError:
            self._log_file = None

    def _append_log(self, lines: deque[str], text: tk.Text, line: str) -> None:
        lines.append(line)
        text.configure(state="normal")
        text.delete("1.0", "end")
        text.insert("end", "\n".join(lines))
        text.insert("end", "\n")
        text.see("end")
        text.configure(state="disabled")

    def destroy(self) -> None:
        self._report_closed = True
        if self._report_after_id is not None:
            self.after_cancel(self._report_after_id)
            self._report_after_id = None
        self._cancel_calibration("窗口已关闭，设备参数需重新读取校验。")
        self._finish_night_recording()
        try:
            self.night_recorder.close()
        except OSError as exc:
            self._log_control(f"关闭连续记录时保存失败: {exc}")
        self.control_serial.disconnect()
        self.data_serial.disconnect()
        self.spi_service.disconnect()
        self._close_session_log_file("closed")
        super().destroy()


def main() -> None:
    app = HostApp()
    app.mainloop()


if __name__ == "__main__":
    main()
