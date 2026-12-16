"""Classic waveform UI adapted to existing W803 P2 + RS6130 V30 UART02."""
from datetime import datetime
from pathlib import Path
import sys
import tkinter as tk
from tkinter import messagebox, ttk

if sys.platform == 'win32':
    import ctypes
    ctypes.windll.user32.SetProcessDPIAware()

import app as legacy
from serial_service import SerialService
from p2_bridge import ALLOWED_COMMANDS, P2Bridge

ROOT = Path(__file__).resolve().parent
legacy.LOG_DIR = ROOT/'logs'
legacy.HOST_BUILD_MARKER = 'P2_WAVEFORM_20261123_UART02'
legacy.COMMON_COMMANDS = (
    ('开始监护并显示波形', 'link start\nlink trace on'),
    ('开启波形', 'link trace on'),
    ('暂停波形', 'link trace off'),
    ('停止监护', 'link stop'),
    ('读取运行状态', 'link status'),
    ('停止并关闭波形', 'link stop\nlink trace off'),
)


class P2SerialService(SerialService):
    def send_command(self, command):
        if command not in ALLOWED_COMMANDS:
            raise ValueError('当前02口仅支持界面列出的link命令；配置请使用六针口P2协议窗口。')
        if self.connection is None:
            raise RuntimeError('请先连接02调试串口')
        wire = (command+'\r\n').encode('ascii')
        if self.connection.write(wire) != len(wire):
            raise OSError('命令未完整发送，请读取运行状态后确认')


class W803WaveformApp(legacy.HostApp):
    def __init__(self):
        self.p2 = P2Bridge()
        self._p2_buffer = bytearray()
        self._p2_manual_stop = False
        self._p2_iq_at = None
        self._p2_wave_paused = False
        self._p2_wrong_port = False
        super().__init__()
        self.control_serial = P2SerialService()
        self.title('MRS6130 睡眠雷达波形 P2 · 02调试口')
        width = min(1680, self.winfo_screenwidth()-100)
        height = min(1100, self.winfo_screenheight()-140)
        self.geometry(f'{width}x{height}')
        self._device_heart_source = True
        self.control_port_var.set('')
        self.control_baud_combo.configure(values=('115200',), state='readonly')
        self.phase_window_var.set('2分钟')
        self.calibration_status_var.set('接02调试口，115200。参数设置仍用六针口P2窗口。')
        self.board_var.set('W803 P2 + RS6130 V30')
        self.phase_summary_var.set('连接02后自动开启波形；请在检测区内保持安静。')
        self.status_vars['heart_rate'].set('等待W803结果；电脑仅绘图')
        self.heart_card_value = tk.StringVar(value='--')
        self.heart_card_source = tk.StringVar(value='')
        self._add_heart_card()
        self.dashboard.set_firmware('W803 P2 / RS6130 V30（待连接核对）')
        self.dashboard.values['applied'].set('安装参数由P2固件管理；在六针协议口读取和设置。')
        self._rename_labels(self)
        # Keep the classic tabs and renderer; let waveforms occupy full width.
        logs = self.trend_notebook.master
        main_panel = logs.master
        for widget in main_panel.winfo_children():
            if widget != logs:
                widget.grid_remove()
        logs.grid_configure(column=0, columnspan=2)
        main_panel.grid_columnconfigure(0, weight=1)
        main_panel.grid_columnconfigure(1, weight=0)
        actions = next(widget for widget in logs.winfo_children()
                       if widget.grid_info().get('row') == 0)
        ttk.Label(actions, textvariable=self.status_vars['heart_rate'], wraplength=500).grid(row=0, column=0, sticky='w')
        for widget in self.phase_waveform_canvas.master.winfo_children():
            if 'textvariable' in widget.keys() and str(widget.cget('textvariable')) == str(self.phase_summary_var):
                widget.configure(wraplength=420)
        self.workspace_notebook.select(1)
        self.trend_notebook.select(self.phase_tab)
        self._log_control('本窗口接TX02/RX02；连接后自动开启IQ转发。六针协议口不能提供原始波形。')
        self._log_control('心率数字来自W803。下方呼吸和心跳曲线由实测IQ生成。')

    def _add_heart_card(self):
        status = self.breath_rate_card.master
        status.grid_columnconfigure(6, weight=1, uniform='status')
        status.grid_slaves(row=0, column=5)[0].grid_configure(column=6)
        heart_card = self._status_card(status, 5, '心率 / 分', self.heart_card_value)
        heart_card.grid_configure(padx=6)
        ttk.Label(heart_card, textvariable=self.heart_card_source, style='CardTitle.TLabel').grid(
            row=2, column=0, sticky='w', pady=(3, 0))

    def _rename_labels(self, parent):
        replacements = {'控制/日志口': '02调试串口（TX02 / RX02）',
                        'MRS6130 雷达监测工作台': 'MRS6130 P2 波形监测'}
        for widget in parent.winfo_children():
            if 'text' in widget.keys():
                text = widget.cget('text')
                if text in replacements:
                    widget.configure(text=replacements[text])
            self._rename_labels(widget)

    def _update_calibration_controls(self):
        for name in ('calibration_save_button', 'calibration_verify_button'):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.configure(state='disabled')

    def _begin_calibration_operation(self, *, save):
        self.calibration_status_var.set('P2参数使用六针协议窗口设置；02仅用于波形及运行调试。')
        return False

    def _begin_mount_transaction(self, kind, *, height=None, pitch=None):
        self.dashboard.values['applied'].set('请在六针口P2窗口设置并读回安装参数。')
        return False

    def _receiver_callback(self, source):
        self._input_generation[source] += 1
        if source == 'control':
            self.p2.reset()
            self._p2_buffer.clear()
            self._p2_iq_at = None
            self._p2_manual_stop = False
            self._p2_wrong_port = False
            self._allow_passive_recording = True
            self._device_heart_source = True
            self.phase_waveform.pause('02连接已变化，等待新IQ')
        generation = self._input_generation[source]
        return lambda event: self.event_queue.put((source, generation, event))

    def _invalidate_inputs(self, *sources):
        super()._invalidate_inputs(*sources)
        if 'control' in sources:
            self.p2.reset()
            self._p2_buffer.clear()
            self._p2_iq_at = None
            self._device_heart_source = True
            self.phase_waveform.pause('连接已断开')
            self._clear_p2_display('连接已断开，等待W803新结果')

    def toggle_device_connection(self):
        connected = self.control_serial.connection is not None
        if connected:
            self._disable_trace()
        super().toggle_device_connection()
        if not connected and self.control_serial.connection is not None:
            self.send_command('link status\nlink trace on')

    def toggle_control_connection(self):
        self.toggle_device_connection()

    def _disable_trace(self):
        if self.control_serial.connection is not None:
            try:
                self.control_serial.send_command('link trace off')
            except Exception as error:
                self._log_control('关闭波形转发未确认：'+str(error))

    def send_command(self, command):
        commands = [part.strip() for part in command.splitlines() if part.strip()]
        if any(part not in ALLOWED_COMMANDS for part in commands):
            messagebox.showwarning('命令不适用', '请使用左侧P2按钮。02口不接收旧版mmwc或校准命令。')
            return
        for part in commands:
            try:
                self.control_serial.send_command(part)
            except Exception as error:
                messagebox.showwarning('发送失败', str(error))
                return
            self._log_control('发→ '+part)
            if part == 'link start':
                self._p2_manual_stop = False
                self._allow_passive_recording = True
                self.status_vars['heart_rate'].set('启动请求已发出，等待实际数据确认')
            elif part == 'link stop':
                self._p2_manual_stop = True
                self._allow_passive_recording = False
                self._monitoring_active = False
                self._finish_night_recording()
                self.p2.clear_heart('停止请求已发出，等待设备确认')
                self.phase_waveform.pause('监护已请求停止')
                self._clear_p2_display(self.p2.reason)
            elif part == 'link trace off':
                self.phase_waveform.pause('波形转发已请求暂停')
                self._request_phase_waveform_redraw()

    def _handle_rx(self, source, data):
        if source != 'control':
            return
        self._p2_buffer.extend(data)
        if not self._p2_wrong_port and b'RS\x01\x01' in self._p2_buffer:
            self._p2_wrong_port = True
            self._log_control('检测到RSP二进制帧：当前接的是六针协议口，请断电换至02调试口。')
            self.phase_summary_var.set('当前为六针协议口，无法显示IQ；请换02调试口。')
        while b'\n' in self._p2_buffer:
            raw, _, tail = self._p2_buffer.partition(b'\n')
            self._p2_buffer[:] = tail
            line = raw.rstrip(b'\r').decode('ascii', errors='replace')
            self._write_session_log('P2_RAW', line)
            for kind, value in self.p2.receive(line, self._monotonic()):
                self._p2_event(kind, value)
        if len(self._p2_buffer) > 8192:
            self._p2_buffer.clear()
            self._log_control('接收行过长，已丢弃该不完整行')

    def _p2_event(self, kind, value):
        now = self._monotonic()
        self._device_heart_source = True
        if kind == 'reset':
            self.phase_waveform.pause(value)
            self._latest_sleep_status = None
            self._latest_sleep_status_at = None
            self._monitoring_active = False
            self._clear_p2_display(value)
            self._request_phase_waveform_redraw()
        elif kind == 'boot':
            self._p2_manual_stop = False
            self._allow_passive_recording = True
            marker = next((word[3:] for word in value.split() if word.startswith('ID=')), value)
            self._firmware_marker = marker
            self.dashboard.set_firmware(marker)
            self._log_control(value)
        elif kind == 'version':
            self.dashboard.set_firmware('W803 P2 / '+value)
            self._log_control('雷达版本 '+value)
        elif kind == 'sleep':
            if not self._p2_manual_stop:
                if legacy.parse_sleep_line(value) is None:
                    self._log_control('已丢弃不完整的SLEEP状态行')
                    return
                self._allow_passive_recording = True
                if not self._monitoring_active:
                    self._monitoring_started_at = now
                self._monitoring_active = True
                self._update_sleep_status(value)
                if self._latest_sleep_status and not self._latest_sleep_status.in_bed:
                    self.p2.clear_heart('已离床，等待新的在床心率')
                self._refresh_home_heart_display()
        elif kind == 'iq':
            if self._p2_manual_stop:
                return
            sample, fields = value
            self._p2_iq_at = now
            self._p2_wave_paused = False
            self._mark_radar_data()
            self._heart_raw_sample_count += 1
            self.phase_waveform.add_sample(sample)
            self._request_phase_waveform_redraw()
            self.status_vars['heart_raw'].set(
                f"源时间{fields['MS']}ms | 5Hz | IQ {self.p2.accepted_iq}帧 | "
                f"距离单元{sample.target_bin} | 重复{self.p2.duplicates} 错误{self.p2.bad}")
        elif kind == 'heart':
            self._write_session_log('P2_HEART', str(value))
            usable = self._p2_context_current()
            fresh = usable and value['publishable'] and bool(value['CORE_FRESH'])
            if self._monitoring_active and not self._p2_manual_stop and self._latest_sleep_status and self._latest_sleep_status.in_bed:
                self._record_heart_estimate(value['CORE_BPM'] if fresh else None,
                    self._wall_time(), confirmed_at=self._wall_time()-value['AGE_MS']/1000 if fresh else None)
            self._refresh_home_heart_display()
        elif kind == 'rxstate':
            if value['STATE'] == 3:
                self._monitoring_active = False
                self._allow_passive_recording = False
                self._finish_night_recording()
                self.phase_waveform.pause('W803接收状态已停止')
            self._refresh_home_heart_display()
        elif kind == 'status':
            if value.startswith('REQUEST START REJECTED'):
                self.status_vars['heart_rate'].set('启动被拒绝；请读取运行状态')
            self._log_control(value)
        elif kind == 'error':
            self._log_control('输入已丢弃：'+value)

    def _p2_context_current(self):
        status = self._latest_sleep_status
        return (not self._p2_manual_stop and not self._p2_wrong_port
                and self.control_serial.connection is not None
                and self._monitoring_active and status is not None and status.in_bed
                and not status.is_active and self._latest_sleep_status_at is not None
                and 0 <= self._wall_time()-self._latest_sleep_status_at <= 5)

    def _refresh_breath_display(self, current):
        if not current:
            self.status_vars['breath_rate'].set('--')
            self.status_vars['breath'].set('等待检测')
            return
        status = self._latest_sleep_status
        if status.breath_valid and status.breath_rate > 0:
            self.status_vars['breath_rate'].set(str(status.breath_rate))
        else:
            self.status_vars['breath_rate'].set('--')

    def _clear_p2_display(self, reason, *, current=False):
        if 'heart_card_value' not in self.__dict__:
            return
        self._latest_heart_rate = 0
        self._latest_heart_rate_at = None
        self.dashboard.update_device_heart_value(None, 0, 0, False, self._wall_time())
        self.heart_card_value.set('--')
        self.heart_card_source.set('')
        self.status_vars['heart_rate'].set(reason)
        self._refresh_breath_display(current)

    def _refresh_home_heart_display(self):
        if 'heart_card_value' not in self.__dict__:
            return
        current = self._p2_context_current()
        value = self.p2.value(self._monotonic()) if current else None
        if value is None:
            self._clear_p2_display('W803：'+self.p2.reason, current=current)
            return
        self._refresh_breath_display(current)
        self._latest_heart_rate = value.bpm if not value.held else 0
        self._latest_heart_rate_at = self._wall_time()-value.age_s if not value.held else None
        self.dashboard.update_device_heart_value(value.bpm, value.age_s, 1, value.held, self._wall_time())
        self.heart_card_value.set(str(value.bpm))
        self.heart_card_source.set('保持值' if value.held else '')
        label = '保持' if value.held else '接受值'
        self.status_vars['heart_rate'].set(
            f'W803 {label} {value.bpm}次/分 · Q{value.quality} · {value.age_s:.1f}秒前 · '+self.p2.reason)

    def _refresh_device_hold_label(self):
        self._refresh_home_heart_display()
        if self._p2_iq_at is not None and self._monotonic()-self._p2_iq_at > 3 and not self._p2_wave_paused:
            self._p2_wave_paused = True
            self.phase_waveform.pause('超过3秒无IQ，波形已分段；可点击开启波形')
            self._request_phase_waveform_redraw()

    def destroy(self):
        self._disable_trace()
        for timer in self.tk.call('after', 'info'):
            self.after_cancel(timer)
        super().destroy()


def main():
    window = W803WaveformApp()
    window.mainloop()


if __name__ == '__main__':
    main()
