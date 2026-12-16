"""Local protocol panel. UART opens only after the user clicks Connect."""
from pathlib import Path
from datetime import datetime
import json,math,queue,struct,threading,time,tkinter as tk
from tkinter import ttk,messagebox
import serial
from serial.tools import list_ports
from rsp_protocol import SerialClient,IDS,RULES,HEART_REASONS,config_decode,config_encode,control_decode,event_decode,rule_support_decode,diagnostics_decode,result_v2_decode
from rsp_protocol import BOOT_STAGES,BOOT_ERRORS,BOOT_CHECKS,boot_status_decode,boot_policy_decode,boot_policy_encode
from rsp_protocol import FIELD_DIAG_BITS,target_diagnostics_decode,firmware_info_decode
ROOT=Path(__file__).resolve().parents[1]
LABELS={'report_ms':'结果上报周期 ms','heartbeat_ms':'保活周期 ms','enabled':'8类事件启用位图（0—255）',
 'br_low':'呼吸下限 ×10','br_high':'呼吸上限 ×10','hr_low':'心率下限 ×10','hr_high':'心率上限 ×10',
 'confirm_ms':'异常确认时间 ms','recover_ms':'恢复确认时间 ms','missing_br_ms':'无可靠呼吸持续时间 ms',
 'missing_hr_ms':'无可靠心率持续时间 ms','long_bed_ms':'连续在床上限 ms','away_ms':'离床未返时间 ms',
 'min_hr_quality':'异常判断最低心率质量（1—3）','reject_harmonic':'排除谐波冲突（1是/0否）',
 'mount_enabled':'安装补偿（1开/0关）','mount_height':'安装高度 cm（0—300）','mount_pitch':'俯角 °（0—80）'}
class Panel:
    def __init__(self,root):
        self.root=root;root.title('睡眠雷达启动自检 P2');root.geometry('1100x830')
        self.jobs=queue.Queue();self.messages=queue.Queue();self.quit=threading.Event();self.worker=None
        self.config=None;self.last_event=0;self.snapshot=None;self.snapshot_at=0;self.rule_supported=0
        self.status=tk.StringVar(value='未连接。协议接六针TX/RX；02口用于烧录和调试。')
        self.value=tk.StringVar(value='心率：—     呼吸：—     在床：未知')
        self.detail=tk.StringVar(value='');self.control=tk.StringVar(value='设备状态：未知');self.alarms=tk.StringVar(value='异常状态：未知')
        self.install=tk.StringVar(value='实际安装设置尚未读回。')
        self.diagnostic=tk.StringVar(value='连接后自动记录算法诊断，无需检测中手动点击。')
        self.boot_summary=tk.StringVar(value='启动自检：尚未连接。');self.boot_policy=None;self.boot_last=None
        self.auto_var=tk.IntVar(value=1);self.source_timeout=tk.StringVar(value='30000');self.frame_timeout=tk.StringVar(value='5000')
        top=ttk.Frame(root,padding=10);top.pack(fill='x')
        ttk.Label(top,text='协议串口').pack(side='left');self.port=ttk.Combobox(top,width=15,state='readonly');self.port.pack(side='left',padx=8)
        ttk.Button(top,text='刷新',command=self.refresh).pack(side='left')
        ttk.Button(top,text='连接',command=self.connect).pack(side='left',padx=8)
        ttk.Button(top,text='断开',command=self.disconnect).pack(side='left')
        ttk.Label(top,text='115200 · 8N1 · 独立二进制协议').pack(side='right')
        ttk.Label(root,textvariable=self.status,wraplength=1020,padding=(12,5)).pack(fill='x')
        ttk.Label(root,textvariable=self.boot_summary,wraplength=1040,padding=(12,3)).pack(fill='x')
        actions=ttk.Frame(root,padding=10);actions.pack(fill='x')
        for title,job in [('开始监护','START'),('停止监护','STOP'),('读取自检','BOOT_STATUS'),('读取状态','CONTROL'),('读取配置','CONFIG_GET'),('实际安装','INSTALL'),('读取统计','STATS'),('算法诊断','DIAGNOSTICS'),('确认已读事件','ACK')]:
            ttk.Button(actions,text=title,command=lambda j=job:self.enqueue(j)).pack(side='left',padx=4)
        tabs=ttk.Notebook(root);tabs.pack(fill='both',expand=True,padx=10,pady=6)
        result=ttk.Frame(tabs,padding=14);tabs.add(result,text='测量与事件')
        ttk.Label(result,textvariable=self.value,font=('Microsoft YaHei UI',19)).pack(anchor='w',pady=8)
        ttk.Label(result,textvariable=self.detail,wraplength=980).pack(anchor='w',pady=6)
        ttk.Label(result,textvariable=self.control,wraplength=980).pack(anchor='w',pady=6)
        ttk.Label(result,textvariable=self.alarms,wraplength=980).pack(anchor='w',pady=6)
        ttk.Label(result,textvariable=self.diagnostic,wraplength=980).pack(anchor='w',pady=6)
        ttk.Label(result,text='保持值继续显示原年龄；有数值不代表高质量。无可靠估计事件不等于呼吸暂停。').pack(anchor='w',pady=8)
        self.event_text=tk.Text(result,height=18,wrap='word');self.event_text.pack(fill='both',expand=True)
        boot=ttk.Frame(tabs,padding=12);tabs.add(boot,text='启动自检与自动运行')
        ttk.Label(boot,text='启动前检查资源、参数和雷达初始化；启动后才检查新采样帧。无人或没有心率不等于自检失败。',wraplength=1000).pack(anchor='w',pady=5)
        self.boot_text=tk.Text(boot,height=16,wrap='word');self.boot_text.pack(fill='both',expand=True,pady=8)
        policy=ttk.Frame(boot);policy.pack(fill='x',pady=6)
        ttk.Checkbutton(policy,text='下次上电自动开始检测',variable=self.auto_var).grid(row=0,column=0,sticky='w',padx=6)
        ttk.Label(policy,text='等待雷达超时 ms').grid(row=1,column=0,sticky='w',padx=6)
        ttk.Entry(policy,textvariable=self.source_timeout,width=12).grid(row=1,column=1,padx=8)
        ttk.Label(policy,text='采样帧超时 ms').grid(row=1,column=2,padx=6)
        ttk.Entry(policy,textvariable=self.frame_timeout,width=12).grid(row=1,column=3,padx=8)
        ttk.Button(policy,text='读取启动设置',command=lambda:self.enqueue('BOOT_POLICY_GET')).grid(row=0,column=2,padx=6)
        ttk.Button(policy,text='应用并保存启动设置',command=self.save_boot_policy).grid(row=0,column=3,padx=6)
        ttk.Label(boot,text='先停止并确认后再修改。应用和保存只决定下一次上电；当前STOP会保持停止，不会被自动启动拉起。\n本版没有全面RAM、Flash、电压或射频性能自检，界面列为未支持。',wraplength=1000).pack(anchor='w',pady=8)
        config=ttk.Frame(tabs,padding=12);tabs.add(config,text='参数')
        self.entries={}
        for i,(key,label) in enumerate(LABELS.items()):
            col=(i//9)*2;row=i%9
            ttk.Label(config,text=label).grid(row=row,column=col,sticky='w',padx=8,pady=8)
            var=tk.StringVar();ttk.Entry(config,textvariable=var,width=16).grid(row=row,column=col+1,padx=12,pady=8);self.entries[key]=var
        options=ttk.Frame(config);options.grid(row=10,column=0,columnspan=4,sticky='w',pady=15)
        ttk.Button(options,text='应用到RAM',command=self.apply).pack(side='left',padx=4)
        ttk.Button(options,text='保存当前RAM配置至Flash',command=self.save).pack(side='left',padx=4)
        ttk.Button(options,text='恢复默认（仅RAM）',command=lambda:self.enqueue('CONFIG_DEFAULT')).pack(side='left',padx=4)
        ttk.Label(config,text='修改和保存要求已停止监护。安装参数在下次开始前由雷达应用并读回；未确认不会启动。\n当前呼吸算法范围12—24次/分，心率频谱范围48—120次/分；报警阈值不会扩大量程。\n位图bit0—7依次为：呼吸低/高、心率低/高、无呼吸估计、无心率估计、在床过久、离床未返。',wraplength=960).grid(row=11,column=0,columnspan=4,sticky='w',pady=10)
        ttk.Label(config,textvariable=self.install,wraplength=960).grid(row=12,column=0,columnspan=4,sticky='w',pady=6)
        field=ttk.Frame(tabs,padding=12);tabs.add(field,text='安装与版本')
        self.field_target=tk.StringVar(value='目标诊断等待读取。')
        self.field_version=tk.StringVar(value='固件版本等待读取。')
        self.field_auto=threading.Event()
        self.field_updated_at=0.0
        field_actions=ttk.Frame(field);field_actions.pack(fill='x',pady=6)
        ttk.Button(field_actions,text='刷新目标',command=lambda:self.enqueue('TARGET_DIAGNOSTICS')).pack(side='left',padx=4)
        ttk.Button(field_actions,text='读取双芯片版本',command=lambda:self.enqueue('FIRMWARE_INFO')).pack(side='left',padx=4)
        def select_field(_):
            if tabs.select()==str(field):self.field_auto.set()
            else:self.field_auto.clear()
        tabs.bind('<<NotebookTabChanged>>',select_field,add='+')
        ttk.Label(field,textvariable=self.field_target,wraplength=980,justify='left').pack(anchor='w',pady=8)
        ttk.Label(field,textvariable=self.field_version,wraplength=980,justify='left').pack(anchor='w',pady=8)
        ttk.Label(field,text='目标诊断显示主要反射簇及其在当前床区内外的位置。体动分数、在床状态和反射簇分别显示。',wraplength=980).pack(anchor='w',pady=6)
        log=ttk.Frame(tabs,padding=8);tabs.add(log,text='通信记录')
        self.log=tk.Text(log,wrap='word');self.log.pack(fill='both',expand=True)
        ttk.Label(log,text='自动保存TX/RX及运行诊断；诊断约每2秒采集，停止确认后自动记录统计。').pack(anchor='w')
        self.refresh();root.protocol('WM_DELETE_WINDOW',self.close);root.after(100,self.update)
    def refresh(self):self.port['values']=[p.device for p in list_ports.comports()]
    def enqueue(self,job,data=None):
        if not self.worker or not self.worker.is_alive():messagebox.showinfo('未连接','请先选择协议串口并连接。');return
        if job=='STOP':self.snapshot=None
        self.jobs.put((job,data))
    def connect(self):
        if self.worker and self.worker.is_alive():return
        port=self.port.get()
        if not port:messagebox.showinfo('选择串口','请选择接在模块六针TX/RX上的串口。');return
        self.quit.clear();self.last_event=0
        while not self.jobs.empty():self.jobs.get_nowait()
        self.worker=threading.Thread(target=self.run,args=(port,),daemon=True);self.worker.start()
    def disconnect(self):self.quit.set()
    def close(self):self.quit.set();self.root.destroy()
    def edited(self):
        if self.config is None:raise ValueError('请先读取配置')
        values=dict(self.config)
        for key,var in self.entries.items():values[key]=int(var.get())
        return values
    def apply(self):
        try:data=config_encode(self.edited())
        except (ValueError,struct.error) as e:messagebox.showerror('参数错误',str(e));return
        self.enqueue('CONFIG_SET',data)
    def save(self):
        try:
            if self.edited()!=self.config:raise ValueError('请先应用到RAM，再保存已生效参数。')
        except ValueError as e:messagebox.showinfo('保存参数',str(e));return
        self.enqueue('CONFIG_SAVE')
    def save_boot_policy(self):
        try:
            if self.boot_policy is None:raise ValueError('请先读取启动设置')
            values=dict(self.boot_policy,automatic=self.auto_var.get(),source_timeout_ms=int(self.source_timeout.get()),frame_timeout_ms=int(self.frame_timeout.get()))
            if not 5000<=values['source_timeout_ms']<=60000 or not 1000<=values['frame_timeout_ms']<=30000:raise ValueError('雷达超时5000—60000 ms；采样超时1000—30000 ms')
            self.enqueue('BOOT_APPLY_SAVE',boot_policy_encode(values))
        except (ValueError,struct.error) as e:messagebox.showerror('启动设置',str(e))
    def read_diagnostic(self,client,write_log,source):
        value=diagnostics_decode(client.exchange(IDS['DIAGNOSTICS']))
        if value['boot_id']!=client.boot:raise RuntimeError('算法诊断启动身份变化')
        valid=bool(value['flags']&2)
        reason='暂无当前原因' if not valid else (HEART_REASONS[value['reason']] if value['reason']<len(HEART_REASONS) else f"原因码 {value['reason']}")
        write_log('DIAGNOSTIC',source=source,reason_valid=valid,reason_text=reason,**value)
        self.messages.put(('diagnostic',value))
    def read_field(self,client,write_log,job):
        if not client.capabilities & FIELD_DIAG_BITS[job]:
            self.messages.put(('field_unsupported',job));return
        decode=target_diagnostics_decode if job=='TARGET_DIAGNOSTICS' else firmware_info_decode
        value=decode(client.exchange(IDS[job]))
        if value['boot_id']!=client.boot:raise RuntimeError('安装诊断的设备启动身份已变化')
        write_log(job,**value)
        self.messages.put((job,value))

    def read_stats(self,client,write_log,source,response=None):
        if response is None:response=client.exchange(IDS['STATS'])
        names=('boot_id','monitor_id','start_ms','stop_ms','duration_ms','in_bed_ms','active_ms','breath_count','heart_count','breath_mean','heart_mean','events','monitoring')
        value=dict(zip(names,struct.unpack('<QIIIIIIIIHHIB7x',response)))
        if value['boot_id']!=client.boot:raise RuntimeError('监护统计启动身份变化')
        write_log('STATS',source=source,**value)
        self.messages.put(('event',f"监护{value['monitor_id']}统计：时长{value['duration_ms']/1000:.1f}秒，在床{value['in_bed_ms']/1000:.1f}秒；合格呼吸快照{value['breath_count']}，合格心率新值{value['heart_count']}；事件转换{value['events']}。"))
        return value
    def run(self,port):
        connection=None;record=None;client=None;end_reason='用户断开'
        try:
            connection=serial.Serial(port,115200,timeout=.05,write_timeout=.5)
            (ROOT/'logs').mkdir(exist_ok=True)
            path=ROOT/'logs'/('P1_'+port+'_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.jsonl')
            record=path.open('w',encoding='utf-8')
            def write_log(direction,**values):
                record.write(json.dumps(dict(time=datetime.now().isoformat(timespec='milliseconds'),direction=direction,**values),ensure_ascii=False)+'\n');record.flush()
            write_log('OPEN',port=port,host_revision='P2_FIELDDIAG_20261203',diagnostic_interval_ms=2000)
            class Port:
                @property
                def timeout(_):return connection.timeout
                @timeout.setter
                def timeout(_,value):connection.timeout=value
                @property
                def write_timeout(_):return connection.write_timeout
                @write_timeout.setter
                def write_timeout(_,value):connection.write_timeout=value
                def write(_,data):
                    write_log('TX',hex=data.hex())
                    count=connection.write(data);write_log('TX_WRITE',requested=len(data),written=count)
                    return count
                def read(_,n):
                    data=connection.read(n)
                    if data:write_log('RX_BYTES',hex=data.hex())
                    return data
            refresh_requested=False;monitor_id=None
            def frame(f):
                nonlocal refresh_requested
                write_log('RX',kind=f.kind,id=f.id,sequence=f.sequence,body=f.body.hex())
                if f.kind==4 and f.id==IDS['RESULT_V2'] and monitor_id is not None:
                    try:result_v2_decode(f.body,client.boot,client.token,monitor_id)
                    except (ValueError,RuntimeError) as e:write_log('REJECTED_PUSH',error=str(e))
                    else:refresh_requested=True
                if f.kind==4 and f.id==IDS['BOOT_PUSH']:
                    state=boot_status_decode(f.body)
                    if not client.boot or state['boot_id']==client.boot:self.messages.put(('boot',state))
            client=SerialClient(Port(),frame)
            preflight=boot_status_decode(client.exchange(IDS['BOOT_STATUS'],scoped=False));self.messages.put(('boot',preflight))
            boot=client.open_link()
            initial_control=control_decode(client.exchange(IDS['CONTROL']));monitor_id=initial_control['monitor_id']
            if client.capabilities&(1<<13):client.exchange(IDS['STREAM'],struct.pack('<I',6))
            self.messages.put(('status',f'已建立会话，启动身份 {boot:016x}；日志 {path}'))
            self.jobs.put(('CONFIG_GET',None));self.jobs.put(('BOOT_POLICY_GET',None));last_poll=0;after=0
            last_diagnostic=float('-inf');stats_monitor=None;last_field=float('-inf');last_field_version=float('-inf')
            self.jobs.put(('FIRMWARE_INFO',None))
            while not self.quit.is_set():
                try:job,data=self.jobs.get_nowait()
                except queue.Empty:job=None;data=None
                if job:
                    extra=data or b''
                    if job in ('CONFIG_SAVE','CONFIG_DEFAULT'):
                        if self.config is None:self.messages.put(('log','请先读取配置。'));continue
                        extra=struct.pack('<I',self.config['revision'])
                    if job=='ACK':id=IDS['EVENT_ACK'];extra=struct.pack('<I',after)
                    elif job=='BOOT_APPLY_SAVE':id=IDS['BOOT_POLICY_SET']
                    else:id=IDS[job]
                    try:
                        if job in FIELD_DIAG_BITS:
                            self.read_field(client,write_log,job)
                            if job=='FIRMWARE_INFO':last_field_version=time.monotonic()
                            else:last_field=time.monotonic()
                            continue
                        if job=='DIAGNOSTICS':
                            self.read_diagnostic(client,write_log,'manual');last_diagnostic=time.monotonic();continue
                        response=client.exchange(id,extra,scoped=job!='BOOT_STATUS')
                        if job=='BOOT_STATUS':self.messages.put(('boot',boot_status_decode(response)))
                        if job in ('BOOT_POLICY_GET','BOOT_APPLY_SAVE'):
                            policy_values=boot_policy_decode(response[:16]);self.messages.put(('boot_policy',(policy_values,response[16])))
                            if job=='BOOT_APPLY_SAVE':
                                saved=client.exchange(IDS['BOOT_POLICY_SAVE'],struct.pack('<I',policy_values['revision']))
                                self.messages.put(('boot_policy',(boot_policy_decode(saved[:16]),saved[16])))
                        write_log('RESULT',job=job,hex=response.hex());self.messages.put(('log',job+' OK '+response.hex()))
                        if job.startswith('CONFIG_'):self.messages.put(('config',config_decode(response[:64])))
                        if job in ('START','STOP','CONTROL'):self.messages.put(('control',control_decode(response)))
                        if job=='INSTALL':self.messages.put(('install',response))
                        if job=='STATS':
                            self.read_stats(client,write_log,'manual',response)
                    except Exception as e:
                        write_log('ERROR',job=job,error=str(e));self.messages.put(('log',job+'：'+str(e)))
                if refresh_requested or time.monotonic()-last_poll>=2:
                    refresh_requested=False
                    self.messages.put(('boot',boot_status_decode(client.exchange(IDS['BOOT_STATUS'],scoped=False))))
                    snapshot=client.snapshot();self.messages.put(('snapshot',snapshot))
                    control=control_decode(client.exchange(IDS['CONTROL']));monitor_id=control['monitor_id'];self.messages.put(('control',control))
                    if getattr(self,'field_auto',None) and self.field_auto.is_set() and time.monotonic()-last_field>=1.0:
                        self.read_field(client,write_log,'TARGET_DIAGNOSTICS');last_field=time.monotonic()
                        if last_field-last_field_version>=5:
                            self.read_field(client,write_log,'FIRMWARE_INFO');last_field_version=time.monotonic()
                    if client.capabilities&(1<<15):
                        support=rule_support_decode(client.exchange(IDS['RULE_SUPPORT']))
                        if support['boot_id']!=client.boot:raise RuntimeError('规则能力启动身份变化')
                        self.messages.put(('support',support['supported']))
                    alerts=client.exchange(IDS['ALERTS']);_,_,enabled,active,unknown,pending,_,_,lost=struct.unpack('<QIIIIIIII',alerts)
                    self.messages.put(('alerts',(enabled,active,unknown,pending,lost)))
                    events=client.exchange(IDS['EVENTS'],struct.pack('<I',after))
                    boot_id,monitor,oldest,latest,overwrites,gap,count=struct.unpack_from('<QIIIIII',events)
                    if boot_id!=client.boot:raise RuntimeError('事件启动身份变化')
                    if gap:self.messages.put(('event',f'事件历史存在缺口；最早{oldest}，累计覆盖{overwrites}条。'))
                    for i in range(count):
                        event=event_decode(events[32+i*32:64+i*32]);after=event['sequence']
                        write_log('EVENT',**event)
                        transition={1:'触发',2:'恢复',3:'数据未知，保留既有状态',4:'结束（停止/条件失效）',5:'恢复观察'}.get(event['transition'],'未知')
                        self.messages.put(('event',f"#{after} {RULES[event['rule']]}：{transition}，原因={event['reason']}，值={event['value']}"))
                    # Optional reads yield to queued actions, especially STOP. Never
                    # insert a diagnostic transaction in front of an explicit STOP.
                    if not self.quit.is_set() and self.jobs.empty():
                        if time.monotonic()-last_diagnostic>=2:
                            self.read_diagnostic(client,write_log,'automatic');last_diagnostic=time.monotonic()
                        if not self.quit.is_set() and self.jobs.empty() and control['state']==0 and not control['monitoring'] and not control['actual_running'] and monitor_id and stats_monitor!=monitor_id:
                            stats=self.read_stats(client,write_log,'automatic_stopped')
                            if not stats['monitoring'] and stats['monitor_id']==monitor_id:stats_monitor=monitor_id
                    last_poll=time.monotonic()
                time.sleep(.02)
        except Exception as e:
            end_reason=str(e)
            if record:write_log('ERROR',job='connection',error=end_reason)
            self.messages.put(('status','连接结束：'+end_reason))
        finally:
            try:
                if connection:connection.close()
            finally:
                if record:
                    try:write_log('CLOSED',reason=end_reason,parser_errors=client.parser.errors if client else None)
                    finally:record.close()
            self.messages.put(('clear',None))
    def update(self):
        try:
            while True:
                kind,value=self.messages.get_nowait()
                if kind=='status':self.status.set(value)
                elif kind=='log':self.log.insert('end',value+'\n');self.log.see('end')
                elif kind=='event':self.event_text.insert('end',value+'\n');self.event_text.see('end')
                elif kind=='config':
                    self.config=value
                    for key,var in self.entries.items():var.set(str(value[key]))
                elif kind=='snapshot':self.snapshot=value;self.snapshot_at=time.monotonic()
                elif kind=='control':
                    state={0:'已停止',1:'运行中',2:'等待雷达执行回执',3:'执行失败/状态未确认'}.get(value['state'],'未知')
                    if value['state']==2 and value['action']==3:state='正在应用并读回安装设置'
                    self.control.set(f"设备状态：{state}；监护会话 {value['monitor_id']}；监护启用 {value['monitoring']}；故障位 0x{value['faults']:x}")
                elif kind=='alerts':
                    enabled,active,unknown,pending,lost=value
                    summary=[]
                    for i,name in enumerate(RULES):summary.append(name+'：'+('停用' if not enabled&(1<<i) else '异常保持/数据未知' if unknown&active&(1<<i) else '异常' if active&(1<<i) else '当前量程不支持评估' if not self.rule_supported&(1<<i) else '未知' if unknown&(1<<i) else '确认中' if pending&(1<<i) else '正常'))
                    self.alarms.set('；'.join(summary)+f'；历史覆盖 {lost}')
                elif kind=='support':self.rule_supported=value
                elif kind=='boot':
                    self.boot_last=value;stage=BOOT_STAGES[value['stage']] if value['stage']<len(BOOT_STAGES) else '未知阶段'
                    reason=BOOT_ERRORS[value['reason']] if value['reason']<len(BOOT_ERRORS) else str(value['reason'])
                    auto={0:'关闭',1:'等待就绪后启动',2:'本次已尝试',3:'本次已抑制，等待手动开始或重上电'}.get(value['auto_state'],'未知')
                    self.boot_summary.set(f"启动自检：{stage}；就绪={value['ready']}；自动策略：{auto}；原因：{reason}；采样回调={value['frames']}")
                    age='未知' if value['remote_age_ms']==0xffffffff else f"{value['remote_age_ms']}ms"
                    lines=[f"启动身份 {value['boot_id']:016x}，监护 {value['monitor_id']}，阶段序号 {value['sequence']}",f"阶段：{stage}；原因：{reason}",f"源最近回执年龄 {age}；新帧基线 {value['frame_base']} → 当前 {value['frames']}",'']
                    for i,name in enumerate(BOOT_CHECKS):
                        bit=1<<i;state='失败' if value['failed']&bit else '通过' if value['passed']&bit else '尚未执行'
                        lines.append(name+'：'+state)
                    lines.extend(['','全面RAM测试、全面Flash测试、供电电压测量、射频性能BIST：未支持',f"默认或回退提示位 0x{value['warnings']:x}；雷达检查 0x{value['radar_tested']:x}/通过0x{value['radar_passed']:x}/失败0x{value['radar_failed']:x}"])
                    self.boot_text.delete('1.0','end');self.boot_text.insert('end','\n'.join(lines))
                elif kind=='boot_policy':
                    self.boot_policy,stored=value;self.auto_var.set(self.boot_policy['automatic'])
                    self.source_timeout.set(str(self.boot_policy['source_timeout_ms']));self.frame_timeout.set(str(self.boot_policy['frame_timeout_ms']))
                    self.messages.put(('log',f"启动设置版本{self.boot_policy['revision']}，已保存={stored}；下次上电自动={self.boot_policy['automatic']}"))
                elif kind=='diagnostic':
                    if value['boot_id']:
                        reason='暂无当前原因' if not value['flags']&2 else (HEART_REASONS[value['reason']] if value['reason']<len(HEART_REASONS) else f"原因码 {value['reason']}")
                        self.diagnostic.set(f"算法 {value['algorithm_id']} rev{value['algorithm_revision']}；模式 { {0:'DIRECT',1:'ROTATE16'}.get(value['mode'],'未知') }；{reason}；最近尝试 {value['last_cost_ms']}ms，跳过 {value['skipped']}，取消 {value['canceled']}；当前故障 0x{value['current_faults']:x}，历史故障 0x{value['history_faults']:x}")
                elif kind=='install':
                    boot,known,enabled,height,pitch,flags,age,revision=struct.unpack('<QBBHHHII',value)
                    self.install.set('实际安装尚无确认。' if not known else f'雷达读回：补偿{enabled}，高度{height}cm，俯角{pitch}°；读回年龄{age/1000:.1f}秒；目标配置版本{revision}；'+('与目标不一致，开始前需应用。' if flags&1 else '与当前有效目标匹配。'))
                elif kind=='TARGET_DIAGNOSTICS':
                    self.field_updated_at=time.monotonic()
                    flags=value['flags']
                    if flags&1:
                        origin={1:'微动',2:'运动'}.get(value['source'],'未知')
                        zone={1:'床区外',2:'床区内'}.get(value['zone'],'床区内外未知')
                        x,y,z=(value[key] for key in ('x_cm','y_cm','z_cm'))
                        target=f'反射簇 {origin}  ·  {zone}  ·  距雷达约 {math.hypot(x,y,z):.0f} cm\n雷达坐标 X {x} / Y {y} / Z {z} cm  ·  簇内点数 {value["points"]}  ·  年龄 {value["target_age_ms"]} ms'
                    else:
                        target='本次未检测到反射簇。' if flags&4 else '暂无当前反射簇。'
                    motion=f'{value["motion_index"]}/100' if flags&2 else '未知'
                    bed={0:'未知',1:'离床',2:'在床'}.get(value['bed'],'未知')
                    self.field_target.set(f'{target}\n算法状态 {bed}  ·  体动 {motion}')
                elif kind=='FIRMWARE_INFO':
                    source={1:'Flash',2:'固件内置参考值',3:'最近加载或应用失败'}.get(value['calibration_origin'],'未知')
                    radar=value['radar'] or '未知'
                    evidence='已由状态回执确认' if value['flags']&2 else '当前状态未确认'
                    self.field_version.set(f'W803  {value["w803"]}\nRS6130  {radar}  ·  {evidence}\n雷达校准来源  {source}')
                elif kind=='field_unsupported':
                    if value=='TARGET_DIAGNOSTICS':
                        self.field_updated_at=0.0
                        self.field_target.set('当前 W803 固件未提供六针目标诊断。')
                    else:self.field_version.set('当前 W803 固件未提供双芯片版本查询。')
                elif kind=='clear':
                    self.field_updated_at=0.0
                    self.field_target.set('通信已断开。')
                    self.field_version.set('固件版本等待读取。')
                    self.snapshot=None;self.rule_supported=0;self.control.set('设备状态：未知（通信已断开）');self.alarms.set('异常状态：未知');self.diagnostic.set('算法诊断已失效（通信断开）。')
                    self.boot_summary.set('通信已断开；启动自检页仅保留上次记录，请重新连接确认。')
        except queue.Empty:pass
        if self.field_updated_at and time.monotonic()-self.field_updated_at>=4:
            self.field_updated_at=0.0
            self.field_target.set('目标诊断已过期，请刷新或切回安装与版本页。')
        r=self.snapshot
        if r is None or time.monotonic()-self.snapshot_at>=6:
            self.value.set('心率：—     呼吸：—     在床：未知');self.detail.set('暂无有效通信快照；不会用保活延续旧结果。')
        else:
            h='—' if r['heart'] is None else str(r['heart']);b='—' if r['breath'] is None else str(r['breath'])
            self.value.set(f"心率：{h}     呼吸：{b}     在床：{ {0:'未知',1:'否',2:'是'}.get(r['bed'],'未知') }")
            age=r['heart_age_ms'];age_text='未知' if age==0xffffffff else f"{(age+(time.monotonic()-self.snapshot_at)*1000)/1000:.1f}秒"
            state={0:'无值',1:'近期估计',2:'保持旧值'}.get(r['heart_state'],'未知')
            self.detail.set(f"心率状态：{state}；质量 Q={r['heart_quality']}；谐波冲突={bool(r['flags']&1)}；年龄={age_text}；测量序号={r['heart_sequence']}；设备故障位=0x{r['device_faults']:x}")
        self.root.after(100,self.update)
def main():
    root=tk.Tk();Panel(root);root.mainloop()
if __name__=='__main__':main()
