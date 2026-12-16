"""RSP P1 independent Python wire reference. Importing never opens a port."""
from dataclasses import dataclass
import struct,time,secrets

MAX_FRAME=256
IDS=dict(CAPS=0x0100,RESULT=0x0101,IDENTITY=0x0102,OPEN=0x0110,LINK_RESULT=0x0111,HEALTH=0x0112,
         START=0x0120,STOP=0x0121,CONTROL=0x0122,SNAPSHOT=0x0123,STREAM=0x0124,
         CONFIG_GET=0x0130,CONFIG_SET=0x0131,CONFIG_SAVE=0x0132,CONFIG_DEFAULT=0x0133,LIMITS=0x0134,INSTALL=0x0135,RULE_SUPPORT=0x0136,
         ALERTS=0x0140,EVENTS=0x0141,EVENT_ACK=0x0142,STATS=0x0150,DIAGNOSTICS=0x0151,TARGET_DIAGNOSTICS=0x0152,FIRMWARE_INFO=0x0153,
         RESULT_PUSH=0x8101,RESULT_V2=0x8102,HEARTBEAT=0x8200,EVENT_PUSH=0x8201)
IDS.update(BOOT_STATUS=0x0103,BOOT_POLICY_GET=0x0161,BOOT_POLICY_SET=0x0162,BOOT_POLICY_SAVE=0x0163,BOOT_PUSH=0x8202)
FIELD_DIAG_BITS={'TARGET_DIAGNOSTICS':1<<19,'FIRMWARE_INFO':1<<20}

def target_diagnostics_decode(data):
    fields=('boot_id','monitor_id','generation','target_age_ms','motion_age_ms','x_cm','y_cm','z_cm',
            'points','source','zone','motion_index','presence','bed','flags','reserved')
    return dict(zip(fields,struct.unpack('<QIIIIhhhHBBBBBBH',data)))

def firmware_info_decode(data):
    boot,age,origin,flags,_,w803,radar=struct.unpack('<QIBBH32s64s',data)
    return dict(boot_id=boot,radar_age_ms=age,calibration_origin=origin,flags=flags,
                w803=w803.split(b'\0',1)[0].decode('ascii'),radar=radar.split(b'\0',1)[0].decode('ascii'))

BOOT_STAGES=['本地启动检查','等待雷达就绪','初始化就绪','正在应用设置或启动','等待新采样帧','采样运行中','已停止','启动或运行故障']
BOOT_ERRORS=['无','任务或资源创建失败','产品UART失败','雷达UART失败','启动随机身份不可用','业务配置存储异常',
             '启动策略存储异常','等待雷达超时','雷达版本或启动接口不匹配','雷达初始化或时钟失败','启停控制失败',
             '安装设置未确认','启动后没有新采样帧','运行中采样停滞']
BOOT_CHECKS=['任务与本地资源','产品UART','雷达UART','启动随机身份','业务配置','启动策略','雷达通信','雷达基础初始化','实际安装与启动','新采样帧']
def boot_status_decode(data):
    if len(data)!=96:raise ValueError('bad boot status')
    names=('boot_id','uptime_ms','sequence','stage','ready','automatic','auto_state','control','monitoring','reason',
           'boot_elapsed_ms','stage_elapsed_ms','required','tested','passed','failed','unsupported','warnings',
           'radar_tested','radar_passed','radar_failed','frame_base','frames','monitor_id','control_error','remote_age_ms','policy_revision')
    return dict(zip(names,struct.unpack('<QQI6BH17I',data)))
def boot_policy_decode(data):
    if len(data)!=16:raise ValueError('bad boot policy')
    schema,length,revision,automatic,reserved,source_ms,frame_ms,reserved2=struct.unpack('<HHIBBHHH',data)
    if schema!=1 or length!=16 or reserved or reserved2:raise ValueError('bad boot policy schema')
    return dict(revision=revision,automatic=automatic,source_timeout_ms=source_ms,frame_timeout_ms=frame_ms)
def boot_policy_encode(policy):
    return struct.pack('<HHIBBHHH',1,16,policy['revision'],policy['automatic'],0,policy['source_timeout_ms'],policy['frame_timeout_ms'],0)
ERRORS={0:'OK',1:'UNSUPPORTED',2:'BAD_LENGTH',3:'BAD_ARGUMENT',4:'BUSY',5:'NOT_READY',6:'CONFLICT',7:'STORAGE',8:'INTERNAL',9:'SESSION_REQUIRED',10:'OLD_SEQUENCE',12:'BOOT_CHANGED'}
RULES=['呼吸偏低','呼吸偏高','心率偏低','心率偏高','持续无可靠呼吸估计','持续无可靠心率估计','连续在床过久','离床后未返回']
HEART_REASONS=['等待在床','等待可靠呼吸','体动','安静积累不足','目标距离单元不稳定','目标锁定中',
               '天线候选不一致','心跳峰值不足','高阶呼吸谐波','等待连续确认','谐波附近等待确认',
               '谐波冲突保持旧值','等待谐波消歧','工程估计','呼吸谐波重叠','窗口容量不足',
               '状态重置','结果过期','资源不足','输入异常','计算预算耗尽','等待更新周期']
def crc(data):
    c=0xffff
    for b in data:
        c^=b<<8
        for _ in range(8):c=((c<<1)^0x1021)&0xffff if c&0x8000 else (c<<1)&0xffff
    return c
@dataclass(frozen=True)
class Frame:
    kind:int
    id:int
    sequence:int
    body:bytes
def encode(kind,id,sequence,body=b''):
    if not 0<sequence<2**32 or kind not in (1,2,4) or len(body)>240:raise ValueError('invalid frame')
    head=b'RS'+struct.pack('<BBBBHIH',1,1,kind,0,id,sequence,len(body))
    return head+body+struct.pack('<H',crc(head[2:]+body))
def decode(data):
    if len(data)<16 or len(data)>256 or data[:2]!=b'RS':raise ValueError('bad frame length/magic')
    major,minor,kind,reserved,id,sequence,n=struct.unpack_from('<BBBBHIH',data,2)
    if (major,minor)!=(1,1) or reserved or kind not in (1,2,4) or not sequence or n!=len(data)-16:raise ValueError('bad header')
    if crc(data[2:-2])!=struct.unpack_from('<H',data,len(data)-2)[0]:raise ValueError('bad CRC')
    return Frame(kind,id,sequence,data[14:-2])
class Parser:
    def __init__(self):self.data=bytearray();self.last_ms=0;self.errors=0
    def feed(self,data,now_ms=None):
        now=int(time.monotonic()*1000) if now_ms is None else now_ms
        result=[]
        if self.data and ((now-self.last_ms)&0xffffffff)>200:
            self.errors+=1;self.data.pop(0)
            # Scan any complete valid frame hidden behind the expired prefix.
            result.extend(self._drain(expire=True))
        for b in data:
            if len(self.data)>=256:self.data.pop(0);self.errors+=1
            self.data.append(b);self.last_ms=now;result.extend(self._drain())
        return result
    def _drain(self,expire=False):
        out=[]
        while self.data:
            if self.data[0]!=0x52 or len(self.data)>1 and self.data[1]!=0x53:self.data.pop(0);continue
            if len(self.data)<14:
                if expire:self.data.pop(0);continue
                break
            n=struct.unpack_from('<H',self.data,12)[0]+16
            if self.data[2:4]!=b'\x01\x01' or self.data[4] not in (1,2,4) or self.data[5] or n>256 or not struct.unpack_from('<I',self.data,8)[0]:
                self.data.pop(0);self.errors+=1;continue
            if len(self.data)<n:
                if expire:self.data.pop(0);continue
                break
            try:out.append(decode(bytes(self.data[:n])));del self.data[:n]
            except ValueError:self.errors+=1;self.data.pop(0)
        return out
CONFIG_FIELDS={
    'revision':(4,'I'),'report_ms':(8,'H'),'heartbeat_ms':(10,'H'),'enabled':(12,'H'),
    'br_low':(16,'H'),'br_high':(18,'H'),'hr_low':(20,'H'),'hr_high':(22,'H'),
    'confirm_ms':(24,'I'),'recover_ms':(28,'I'),'missing_br_ms':(32,'I'),'missing_hr_ms':(36,'I'),
    'long_bed_ms':(40,'I'),'away_ms':(44,'I'),'min_hr_quality':(48,'B'),'reject_harmonic':(49,'B'),
    'mount_enabled':(50,'B'),'mount_height':(52,'H'),'mount_pitch':(54,'H')}
def config_decode(data):
    if len(data)!=64 or struct.unpack_from('<HH',data)!=(1,64):raise ValueError('bad config')
    return {key:struct.unpack_from('<'+fmt,data,offset)[0] for key,(offset,fmt) in CONFIG_FIELDS.items()}
def config_encode(values):
    out=bytearray(64);struct.pack_into('<HH',out,0,1,64)
    for key,(offset,fmt) in CONFIG_FIELDS.items():struct.pack_into('<'+fmt,out,offset,values[key])
    return bytes(out)
def result_decode(data):
    if len(data)!=56:raise ValueError('bad result')
    uptime,generation,presence,bed,motion,sleep,br,hr,bs,hs,hk,hq,ba,ha,bseq,hseq,ins,outs,flags,faults=struct.unpack('<QIBBBBHHBBBBIIIIIIII',data)
    return dict(uptime_ms=uptime,generation=generation,presence=presence,bed=bed,motion=motion,sleep_state=sleep,
        breath=None if br==65535 else br/10,heart=None if hr==65535 else hr/10,
        breath_state=bs,heart_state=hs,heart_kind=hk,heart_quality=hq,
        breath_age_ms=ba,heart_age_ms=ha,breath_sequence=bseq,heart_sequence=hseq,
        in_bed_s=ins,out_bed_s=outs,flags=flags,faults=faults)
def control_decode(data):
    if len(data)!=32:raise ValueError('bad control')
    boot,monitor,operation,state,actual,monitoring,action,error,faults=struct.unpack('<QIQBBBBII',data)
    return dict(boot_id=boot,monitor_id=monitor,operation=operation,state=state,actual_running=actual,monitoring=monitoring,action=action,error=error,faults=faults)
def event_decode(data):
    if len(data)!=32:raise ValueError('bad event')
    seq,uptime,monitor,rule,transition,reason,value,threshold,measurement,reserved=struct.unpack('<IQIBBHHHII',data)
    return dict(sequence=seq,uptime_ms=uptime,monitor_id=monitor,rule=rule,transition=transition,reason=reason,
        value=value,threshold=threshold,measurement_sequence=measurement,reserved=reserved)
def rule_support_decode(data):
    if len(data)!=48:raise ValueError('bad rule support')
    values=struct.unpack_from('<QIIIIIIII',data)
    out=dict(zip(('boot_id','monitor_id','revision','enabled','supported','unsupported','unknown','active','pending'),values))
    out['reasons']=list(data[40:48]);return out
def diagnostics_decode(data):
    if len(data)!=88:raise ValueError('bad diagnostics')
    fields=struct.unpack('<QIIIIHH16s11I',data)
    out=dict(zip(('boot_id','monitor_id','flags','current_faults','history_faults','algorithm_revision','mode','algorithm_id',
                  'reason','reason_age_ms','epoch','last_cost_ms','last_lag_ms','attempts','completed','canceled','budget','skipped','rx_state'),fields))
    out['algorithm_id']=out['algorithm_id'].split(b'\0',1)[0].decode('ascii');return out
def result_v2_decode(data,boot,token,monitor=None):
    if len(data)!=80:raise ValueError('bad result v2')
    identity,session,cycle,faults=struct.unpack_from('<QQII',data)
    if identity!=boot or session!=token or (monitor is not None and cycle!=monitor):raise ConnectionChanged('结果身份或监护编号不匹配')
    out=result_decode(data[24:]);out.update(boot_id=identity,monitor_id=cycle,device_faults=faults);return out
class ProtocolError(RuntimeError):
    def __init__(self,code,detail=0):self.code=code;self.detail=detail;super().__init__(f'{ERRORS.get(code,code)} detail={detail}')
class ConnectionChanged(RuntimeError):pass
class SerialClient:
    """Single worker owns this client and its serial-like object.

    open_link is read-only. start/stop/configuration are explicit requests.
    A timeout never automatically replays a write with a new sequence/session.
    """
    def __init__(self,port,on_frame=None):
        self.port=port;self.parser=Parser();self.sequence=0;self.token=0;self.boot=0;self.on_frame=on_frame;self.capabilities=0
    def exchange(self,id,extra=b'',scoped=True):
        if scoped and not self.token:raise ConnectionChanged('通信会话未建立')
        self.sequence+=1
        if self.sequence>=2**32:raise ConnectionChanged('序号用尽，请重新连接')
        request=encode(1,id,self.sequence,(struct.pack('<Q',self.token) if scoped else b'')+extra)
        start=time.monotonic();deadline=start+2.4;last=-1.0;attempts=0
        self.last_response_delay_ms=0
        def budget():
            remaining=deadline-time.monotonic()
            if remaining<=0:raise TimeoutError('请求超时：操作结果可能未知，请读取状态确认；未自动重新执行')
            return remaining
        def io(method,arg,attribute):
            remaining=budget();has_timeout=hasattr(self.port,attribute)
            if method=='read' and attempts<3:remaining=min(remaining,max(0.0,last+.8-time.monotonic()))
            original=getattr(self.port,attribute,None)
            limited=remaining if original is None else min(original,remaining)
            changed=has_timeout and limited!=original
            if changed:setattr(self.port,attribute,limited)
            try:return getattr(self.port,method)(arg)
            finally:
                if changed:setattr(self.port,attribute,original)
        while True:
            budget()
            now=time.monotonic()
            if attempts<3 and (attempts==0 or now-last>=.8):
                written=io('write',request,'write_timeout');budget()
                if written!=len(request):raise ConnectionChanged('串口未完整发送请求')
                last=now;attempts+=1
            data=io('read',512,'timeout');budget()
            frames=self.parser.feed(data);budget()
            matched=None
            for frame in frames:
                budget()
                if self.on_frame:self.on_frame(frame)
                budget()
                if frame.id==IDS['HEARTBEAT'] and len(frame.body)==36:
                    boot=struct.unpack_from('<Q',frame.body)[0]
                    if self.boot and boot!=self.boot:
                        self.token=0;raise ConnectionChanged('设备已重启，请重新连接')
                if frame.kind!=2 or frame.id!=id or frame.sequence!=self.sequence:continue
                if len(frame.body)<(12 if scoped else 4):continue
                if scoped and struct.unpack_from('<Q',frame.body,4)[0]!=self.token:continue
                if matched is None:matched=frame
            # Process the complete read batch, including a reboot heartbeat or
            # boot notification following the reply, before returning it.
            if matched is not None:
                code,detail=struct.unpack_from('<HH',matched.body)
                budget()
                if code:raise ProtocolError(code,detail)
                self.last_response_delay_ms=int((time.monotonic()-start)*1000)
                budget()
                return matched.body[12 if scoped else 4:]
    def open_link(self):
        capabilities=self.exchange(IDS['CAPS'],scoped=False)
        if len(capabilities)!=64:raise ValueError('能力数据长度错误')
        self.capabilities=struct.unpack_from('<I',capabilities,4)[0]
        identity=self.exchange(IDS['IDENTITY'],scoped=False)
        if len(identity)!=28:raise ValueError('设备身份长度错误')
        self.boot=struct.unpack_from('<Q',identity)[0]
        if not self.boot:raise ConnectionChanged('设备启动身份不可用')
        self.token=secrets.randbits(64) or 1
        data=self.exchange(IDS['OPEN'],struct.pack('<Q',self.boot))
        if len(data)!=24 or struct.unpack_from('<Q',data,16)[0]!=self.boot:raise ConnectionChanged('启动身份绑定失败')
        return self.boot
    def snapshot(self):
        data=self.exchange(IDS['SNAPSHOT'])
        if len(data)!=72 or struct.unpack_from('<Q',data)[0]!=self.boot:raise ConnectionChanged('快照启动身份不匹配')
        result=result_decode(data[16:]);result['monitor_id'],result['device_faults']=struct.unpack_from('<II',data,8)
        # Include the whole transaction delay as a conservative age bound,
        # including a possible cached reply following retransmission.
        for key,state in [('heart_age_ms','heart_state'),('breath_age_ms','breath_state')]:
            if result[key]!=0xffffffff:
                result[key]=min(0xfffffffe,result[key]+self.last_response_delay_ms)
                if result[state] and result[key]>10000:result[state]=2
        return result
