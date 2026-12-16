"""Customer-facing Tk monitor for the MRS6130 six-pin product port."""
from collections import deque
import math
from queue import Empty, Queue
from threading import Event, Thread
import time
import tkinter as tk
from tkinter import ttk

from serial.tools import list_ports
from monitor_data import STALE_S, load_replay, run_live, view_vital

BG = '#eef3f9'
PAPER = '#ffffff'
INK = '#152740'
MUTED = '#52657d'
BORDER = '#d9e4ef'
BLUE = '#2354bc'
TEAL = '#08766d'
HEART = '#b73f62'
WARN = '#955011'
PALE = '#e8effb'
FONT = 'Microsoft YaHei UI'
METRICS = (('heart', '心率', '次 / 分', HEART), ('breath', '呼吸率', '次 / 分', TEAL))
SPAN = 180
BED = {0: '待判断', 1: '离床', 2: '在床'}
SLEEP = {0: '待判断', 1: '离床', 2: '在床活动', 3: '在床安静', 4: '疑似睡眠'}


def label(parent, text='', size=11, color=INK, bg=PAPER, bold=False):
    return tk.Label(parent, text=text, font=(FONT, size, 'bold' if bold else 'normal'),
                    fg=color, bg=bg, anchor='w', bd=0, highlightthickness=0)


class Monitor(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title('MRS6130 睡眠雷达监测')
        self.geometry('1190x755')
        self.minsize(900, 675)
        self.configure(bg=BG)
        self.protocol('WM_DELETE_WINDOW', self.shutdown)
        self.events = Queue()
        self.commands = Queue()
        self.cancel = None
        self.mode = 'idle'
        self.frame = None
        self.target = None
        self.notice = ''
        self.action_pending = False
        self.replay = []
        self.replay_index = 0
        self.replay_anchor = 0.0
        self.trends = {key: deque() for key, *_ in METRICS}
        self.trend_keys = {}
        self.identity = None
        self.last_draw = 0.0
        self.build()
        self.refresh_ports()
        self.refresh()
        self.after(70, self.tick)

    def card(self, parent):
        return tk.Frame(parent, bg=PAPER, highlightthickness=1, highlightbackground=BORDER)

    def build(self):
        style = ttk.Style(self)
        style.theme_use('clam')
        common = dict(font=(FONT, 10, 'bold'), padding=(12, 7), borderwidth=1,
                      bordercolor=BORDER, lightcolor=PAPER, darkcolor=PAPER)
        style.configure('Demo.TButton', foreground=INK, background=PAPER, **common)
        style.configure('Main.Demo.TButton', foreground='white', background=BLUE, **common)
        style.map('Demo.TButton', background=[('disabled', PALE), ('active', PALE)],
                  foreground=[('disabled', MUTED)], bordercolor=[('focus', BLUE)])
        style.map('Main.Demo.TButton', background=[('disabled', PALE), ('active', '#1c4396')],
                  foreground=[('disabled', MUTED)], bordercolor=[('focus', INK)])
        style.configure('Demo.TCombobox', padding=6, font=(FONT, 10))

        page = tk.Frame(self, bg=BG, padx=24, pady=17)
        page.pack(fill='both', expand=True)
        top = tk.Frame(page, bg=BG)
        top.pack(fill='x', pady=(0, 14))
        title = tk.Frame(top, bg=BG)
        title.pack(side='left')
        label(title, '睡眠雷达监测', 24, bg=BG, bold=True).pack(anchor='w')
        label(title, 'MRS6130   |   生命体征与在床状态', 10, MUTED, BG).pack(anchor='w', pady=(3, 0))
        self.mode_label = label(top, '', 11, BLUE, PALE, True)
        self.mode_label.configure(padx=14, pady=8)
        self.mode_label.pack(side='right')

        toolbar = self.card(page)
        toolbar.pack(fill='x', pady=(0, 13), ipady=9)
        label(toolbar, '设备串口', 10, MUTED).pack(side='left', padx=(15, 7))
        self.port = ttk.Combobox(toolbar, width=10, state='readonly', style='Demo.TCombobox')
        self.port.pack(side='left', padx=(0, 8))
        self.refresh_button = self.button(toolbar, '刷新', self.refresh_ports)
        self.connect_button = self.button(toolbar, '连接设备', self.connect, primary=True)
        self.disconnect_button = self.button(toolbar, '断开', self.disconnect)
        self.replay_button = self.button(toolbar, '实录回放', self.toggle_replay, side='right')
        self.stop_button = self.button(toolbar, '停止监护', lambda: self.send_action('STOP'), side='right')
        self.start_button = self.button(toolbar, '开始监护', lambda: self.send_action('START'), side='right')

        overview = tk.Frame(page, bg=BG)
        overview.pack(fill='x', pady=(0, 13))
        self.values = {}
        for col, (key, name, unit, color) in enumerate((*METRICS, ('bed', '在床状态', '', BLUE),
                                                      ('sleep', '当前状态', '', INK))):
            overview.columnconfigure(col, weight=1, uniform='card')
            block = self.card(overview)
            block.grid(row=0, column=col, sticky='nsew', padx=(0, 12 if col < 3 else 0))
            tk.Frame(block, width=4, bg=color).pack(side='left', fill='y')
            body = tk.Frame(block, bg=PAPER, padx=12, pady=10)
            body.pack(fill='both', expand=True)
            label(body, name, 11, MUTED, bold=True).pack(anchor='w')
            value = label(body, '—', 24 if unit else 20, color, bold=True)
            value.pack(anchor='w', pady=(3, 2))
            detail = label(body, unit, 10, MUTED)
            detail.pack(anchor='w')
            self.values[key] = value, detail, unit

        details = tk.Frame(page, bg=BG)
        details.pack(fill='both', expand=True)
        details.columnconfigure(0, weight=1)
        details.rowconfigure(0, weight=1)
        trends = self.card(details)
        trends.grid(row=0, column=0, sticky='nsew', padx=(0, 12))
        aside = self.card(details)
        aside.grid(row=0, column=1, sticky='ns')
        label(trends, '生命体征趋势', 15, bold=True).pack(fill='x', padx=15, pady=(12, 2))
        label(trends, '最近 3 分钟 · 每个点代表一次新估计', 10, MUTED).pack(fill='x', padx=15, pady=(0, 4))
        self.charts = {}
        for key, name, unit, color in METRICS:
            label(trends, name+' · '+unit, 10, color, bold=True).pack(fill='x', padx=15, pady=(3, 0))
            canvas = tk.Canvas(trends, bg=PAPER, height=94, highlightthickness=0)
            canvas.pack(fill='both', expand=True, padx=9)
            self.charts[key] = (canvas, color)
        label(aside, '设备与位置', 15, bold=True).pack(fill='x', padx=16, pady=(12, 8))
        self.info = {}
        for key, title_text in (('device', '采样状态'), ('updated', '数据时间'),
                                ('target', '反射簇位置'), ('range', '距雷达')):
            label(aside, title_text, 10, MUTED).pack(fill='x', padx=16, pady=(9, 1))
            val = label(aside, '—', 11, bold=True)
            val.configure(width=17)
            val.pack(fill='x', padx=16)
            self.info[key] = val

        self.bottom = label(page, '', 10, MUTED, BG)
        self.bottom.pack(fill='x', pady=(12, 0))

    def button(self, row, text, command, primary=False, side='left'):
        style = 'Main.Demo.TButton' if primary else 'Demo.TButton'
        widget = ttk.Button(row, text=text, style=style, command=command)
        widget.pack(side=side, padx=(0, 8))
        return widget

    def refresh_ports(self):
        available = [port.device for port in sorted(list_ports.comports())]
        previous = self.port.get()
        self.port.configure(values=available)
        self.port.set(previous if previous in available else (available[0] if len(available) == 1 else ''))
        if self.mode == 'idle':
            self.notice = '' if available else '接入六针 USB 转串口后，点击「刷新」。'
            self.refresh()

    def connect(self):
        port = self.port.get()
        if self.mode != 'idle' or not port:
            return
        self.clear()
        self.mode = 'connecting'
        self.cancel = Event()
        self.commands = Queue()
        Thread(target=run_live, args=(port, self.commands, self.cancel,
                                     lambda k, v: self.events.put((k, v))), daemon=True).start()
        self.refresh()

    def disconnect(self):
        if self.cancel:
            self.cancel.set()
            self.mode = 'closing'
            self.clear()
            self.refresh()

    def shutdown(self):
        if self.cancel:
            self.cancel.set()
        self.destroy()

    def send_action(self, action):
        if self.mode == 'live' and not self.action_pending:
            self.action_pending = True
            if action == 'STOP':
                self.clear()
                self.action_pending = True
            self.notice = '等待设备确认监护操作…'
            self.commands.put(action)
            self.refresh()

    def toggle_replay(self):
        if self.mode == 'replay':
            self.mode = 'idle'
            self.clear()
            self.refresh()
            return
        if self.mode != 'idle':
            return
        try:
            self.replay = load_replay()
        except (OSError, ValueError) as exc:
            self.notice = f'无法打开实录 · {exc}'
            self.refresh()
            return
        self.clear()
        self.mode = 'replay'
        first_dual = next((i for i, sample in enumerate(self.replay)
                           if all(view_vital(sample[3], key)[1] == 1 for key, *_ in METRICS)), 0)
        start = self.replay[first_dual][0]
        preview = start
        for sample in self.replay[first_dual:]:
            if sample[0] > start + 75 or not all(view_vital(sample[3], key)[1] for key, *_ in METRICS):
                break
            preview = sample[0]
        first_dual = next(i for i, sample in enumerate(self.replay) if sample[0] == preview)
        for sample in self.replay[:first_dual + 1]:
            if sample[0] >= preview - SPAN:
                self.accept(sample)
        self.replay_index = first_dual + 1
        self.replay_anchor = time.monotonic() - preview / 4
        self.refresh()

    def clear(self):
        self.frame = self.target = self.identity = None
        self.notice = ''
        self.action_pending = False
        self.trend_keys.clear()
        for points in self.trends.values():
            points.clear()

    def accept(self, packet):
        stamp, _, boot_id, result, control, boot, target = packet
        stale_gap = bool(self.frame and stamp - self.frame[0] >= STALE_S)
        self.frame = packet
        self.target = target
        identity = (boot_id, result['monitor_id'], result['generation'])
        changed = identity != self.identity
        if self.identity and identity[:2] != self.identity[:2]:
            for points in self.trends.values():
                points.clear()
            self.trend_keys.clear()
        self.identity = identity
        for key, *_ in METRICS:
            points = self.trends[key]
            ready = bool(control['actual_running'] and control['monitoring'] and control['state'] == 1 and boot['stage'] == 5)
            number, state, age = view_vital(result, key) if ready else (None, 0, 0)
            sig = (*identity, result[key+'_sequence'])
            if changed or stale_gap or state != 1:
                if points and points[-1][1] is not None:
                    points.append((stamp, None))
            if state == 1 and sig[-1] and self.trend_keys.get(key) != sig:
                position = stamp - age
                if points and position < points[-1][0]:
                    position = stamp
                points.append((position, number))
                self.trend_keys[key] = sig
            while points and points[0][0] < stamp - SPAN - 15:
                points.popleft()

    def now(self):
        if self.mode == 'replay':
            return min(self.replay[-1][0], (time.monotonic() - self.replay_anchor) * 4)
        return time.monotonic()

    def tick(self):
        refresh = False
        while True:
            try:
                kind, value = self.events.get_nowait()
            except Empty:
                break
            if kind == 'closed':
                self.cancel = None
                previous = self.notice
                self.clear()
                self.notice = previous
                self.mode = 'idle'
            elif self.mode != 'closing':
                if kind == 'connected':
                    self.mode = 'live'
                elif kind == 'frame':
                    self.accept(value)
                    if value[4]['state'] != 2:
                        self.action_pending = False
                        if self.notice.startswith(('等待设备', '暂未收到')):
                            self.notice = ''
                elif kind == 'target':
                    self.target = value
                elif kind in ('notice', 'gap', 'error'):
                    self.notice = value
                    self.action_pending = False
                    if kind != 'notice':
                        self.frame = self.target = None
                        for points in self.trends.values():
                            if points and points[-1][1] is not None:
                                points.append((time.monotonic(), None))
            refresh = True
        if self.mode == 'replay':
            now = self.now()
            while self.replay_index < len(self.replay) and self.replay[self.replay_index][0] <= now:
                self.accept(self.replay[self.replay_index])
                self.replay_index += 1
                refresh = True
        if refresh or time.monotonic() - self.last_draw > .45:
            self.last_draw = time.monotonic()
            self.refresh()
        self.after(70, self.tick)

    def refresh(self):
        now = self.now()
        valid = bool(self.frame and now - self.frame[0] < STALE_S)
        control = self.frame[4] if valid else None
        self.mode_label.configure(text={'idle': '设备未连接', 'connecting': '正在连接',
                                        'closing': '正在断开', 'live': '正在接收' if valid else '等待数据',
                                        'replay': '离线实录  ·  4×'}[self.mode])
        self.connect_button.configure(state='normal' if self.mode == 'idle' and self.port.get() else 'disabled')
        self.disconnect_button.configure(state='normal' if self.mode in ('live', 'connecting') else 'disabled')
        self.replay_button.configure(state='normal' if self.mode in ('idle', 'replay') else 'disabled',
                                     text='退出回放' if self.mode == 'replay' else '实录回放')
        can_control = bool(control and self.mode == 'live' and not self.action_pending and control['state'] != 2)
        self.start_button.configure(state='normal' if can_control and not control['monitoring'] else 'disabled')
        self.stop_button.configure(state='normal' if can_control and control['monitoring'] else 'disabled')
        self.refresh_button.configure(state='normal' if self.mode == 'idle' else 'disabled')
        self.port.configure(state='readonly' if self.mode == 'idle' else 'disabled')
        running = bool(control and control['actual_running'] and control['monitoring'] and control['state'] == 1 and self.frame[5]['stage'] == 5)
        snapshot = self.frame[3] if running else None
        for key, *_ in METRICS:
            value, status, unit = self.values[key]
            rate, state, age = view_vital(snapshot, key, max(0, now-self.frame[0])) if snapshot else (None, 0, 0)
            value.configure(text=f'{rate:g}' if rate is not None else '—')
            suffix = '等待在床' if snapshot and snapshot['bed'] != 2 else '等待有效测量'
            if state == 1:
                suffix = f'近期估计 · {age:.0f} 秒前'
            elif state == 2:
                suffix = f'保持值 · {age:.0f} 秒前'
            elif not running:
                suffix = '等待采样'
            status.configure(text=f'{unit}   {suffix}')
        self.values['bed'][0].configure(text=BED.get(snapshot['bed'], '待判断') if snapshot else '—')
        self.values['bed'][1].configure(text='雷达检测区域')
        self.values['sleep'][0].configure(text=SLEEP.get(snapshot['sleep_state'], '待判断') if snapshot else '—')
        self.values['sleep'][1].configure(text='雷达状态')
        device = '—'
        if control:
            device = ('采样运行中' if running else {0: '监护已停止', 1: '等待采样',
                       2: '等待设备确认', 3: '设备异常'}.get(control['state'], '等待状态'))
            if self.frame[5]['stage'] == 7:
                device = '设备自检异常'
        self.info['device'].configure(text=device)
        updated = self.frame[1].strftime('%H:%M:%S') if valid else '—'
        self.info['updated'].configure(text=updated + (' · 实录' if self.mode == 'replay' and valid else ''))
        position = distance = '—'
        if snapshot and self.target:
            received, target = self.target
            age = target['target_age_ms']/1000 + max(0, now-received)
            if (age < 2.5 and target['monitor_id'] == snapshot['monitor_id'] and
                    target['generation'] == snapshot['generation'] and target['flags'] & 1):
                position = {1: '床区外', 2: '床区内'}.get(target['zone'], '床区待判断')
                distance = f'{math.hypot(target["x_cm"], target["y_cm"], target["z_cm"]):.0f} cm'
        self.info['target'].configure(text=position)
        self.info['range'].configure(text=distance)
        footer = {'idle': '将 USB 转串口接到模块六针产品口，然后选择串口。',
                  'live': f'{self.port.get()}  ·  六针产品口  ·  115200 8N1',
                  'connecting': '正在读取设备信息…', 'closing': '正在释放串口…',
                  'replay': '历史记录 · 2026-12-03'}[self.mode]
        if self.mode == 'replay' and self.replay_index >= len(self.replay):
            footer += '  ·  回放结束'
        self.bottom.configure(text=self.notice or footer, fg=WARN if self.notice else MUTED,
                              wraplength=max(750, self.winfo_width()-48))
        for key, *_ in METRICS:
            self.draw(key, now)

    def draw(self, key, now):
        canvas, color = self.charts[key]
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 80 or height < 58:
            return
        points = [(stamp, rate) for stamp, rate in self.trends[key] if now - SPAN <= stamp <= now]
        values = [rate for _, rate in points if rate is not None]
        low, high = (40, 100) if key == 'heart' else (8, 30)
        if values:
            low, high = min(low, math.floor(min(values))), max(high, math.ceil(max(values)))
        left, right, top, bottom = 40, width-13, 9, height-22
        canvas.delete('all')
        for rate in (low, (high+low)/2, high):
            y = bottom - (rate-low)/(high-low)*(bottom-top)
            canvas.create_line(left, y, right, y, fill=BORDER)
            canvas.create_text(left-7, y, text=f'{rate:g}', anchor='e', fill=MUTED, font=(FONT, 9))
        for idx, text in enumerate(('3 分钟前', '2 分钟前', '1 分钟前', '最新')):
            x = left + (right-left)*idx/3
            canvas.create_line(x, top, x, bottom, fill=BORDER, dash=(2, 5))
            canvas.create_text(x, bottom+12, text=text, anchor='e' if idx == 3 else 'w' if idx == 0 else 'center',
                               fill=MUTED, font=(FONT, 9))
        previous = None
        for stamp, rate in points:
            if rate is None:
                previous = None
                continue
            x = left + (right-left)*(1-(now-stamp)/SPAN)
            y = bottom - (rate-low)/(high-low)*(bottom-top)
            if previous and stamp-previous[0] < 12:
                canvas.create_line(previous[1], previous[2], x, y, fill=color, width=2)
            canvas.create_oval(x-2, y-2, x+2, y+2, fill=color, outline='')
            previous = stamp, x, y
        if not values:
            canvas.create_text((left+right)/2, (top+bottom)/2, text='等待新估计', fill=MUTED, font=(FONT, 10))


if __name__ == '__main__':
    Monitor().mainloop()