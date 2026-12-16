"""Versioned device-side heart estimates. Parsing only; no device actions."""
from dataclasses import dataclass

MAX_AGE_MS=10000
MAX_HELD_AGE_MS=45000
STATE_NAMES={0:'设备端不支持或资源不足',1:'设备端采集中',2:'设备端信号无效',
             3:'设备端估计',4:'设备端保持',5:'设备端结果过期',6:'设备端超出支持范围'}
REASON_NAMES={0:'等待在床数据',1:'等待稳定呼吸',2:'动作干扰',3:'安静数据不足',
    4:'目标距离不稳定',5:'距离单元采集中',6:'天线结果不一致',7:'频谱峰值不足',
    8:'呼吸高次谐波冲突',9:'候选确认中',10:'候选谐波冲突确认中',11:'谐波冲突保持',
    12:'等待谐波分离',13:'工程候选值',14:'谐波重叠候选',15:'缓存容量不足',
    16:'等待重新采集',17:'结果过期',18:'运行资源不足',19:'输入无效',20:'计算超时，等待下一次估计',
    21:'等待新估计，保留未过期结果',22:'心率计时基准异常，需复位核对'}

@dataclass(frozen=True)
class DeviceHeartEstimate:
    sequence:int
    generation:int
    report_ms:int
    confirm_ms:int
    bpm:int|None
    raw_bpm:int
    state:int
    quality:str
    reason:str
    age_ms:int|None
    support:int
    target_bin:int|None
    harmonic_conflict:bool
    cost_ms:int
    max_cost_ms:int
    heap_free:int
    min_heap_free:int
    stack_free:int
    dropped:int

    @property
    def fresh(self):return self.state==3 and self.bpm is not None

def held_device_heart(estimate):
    """Original core holding, explicitly excluded from fresh HR/statistics."""
    if estimate.state!=5 or not 48<=estimate.raw_bpm<=120 or estimate.age_ms is None:
        return None
    if not MAX_AGE_MS<estimate.age_ms<=MAX_HELD_AGE_MS:return None
    if ((estimate.report_ms-estimate.confirm_ms)&0xffffffff)!=estimate.age_ms:return None
    return estimate.raw_bpm,estimate.age_ms

def parse_device_heart_line(line):
    if not line.startswith('HRDEV '):return None
    fields={}
    for token in line.split()[1:]:
        if token.count('=')!=1:return None
        key,value=token.split('=',1)
        if key in fields or not key or not value or not all('0'<=c<='9' for c in value):return None
        fields[key]=int(value)
    required={'VER','SEQ','GEN','MS','CONF','HR','RAW','STATE','Q','REASON','BIN','ANT','AGE','COST','MAX','HEAP','MINHEAP','STACK','DROP','HCON'}
    if not required.issubset(fields):return None
    if fields['VER']!=1 or fields['STATE'] not in STATE_NAMES or fields['Q'] not in (0,1,2,3):return None
    if fields['REASON'] not in REASON_NAMES or not 0<=fields['ANT']<=3 or fields['HCON'] not in (0,1):return None
    if any(not 0<=fields[k]<=65535 for k in ('HR','RAW','BIN')):return None
    if any(not 0<=fields[k]<=0xffffffff for k in ('SEQ','GEN','MS','CONF','AGE','COST','MAX','HEAP','MINHEAP','STACK','DROP')):return None
    if not fields['SEQ'] or not fields['GEN']:return None
    state=fields['STATE'];hr=fields['HR'];age=fields['AGE']
    if state in (3,4):
        if not 48<=hr<=120 or age>MAX_AGE_MS or fields['RAW']!=hr:return None
        if ((fields['MS']-fields['CONF'])&0xffffffff) != age:return None
    elif hr!=0:return None
    if state in (0,1,2,6) and age!=0xffffffff:return None
    return DeviceHeartEstimate(sequence=fields['SEQ'],generation=fields['GEN'],report_ms=fields['MS'],confirm_ms=fields['CONF'],
        bpm=hr if state in (3,4) else None,raw_bpm=fields['RAW'],state=state,
        quality={0:'--',1:'低',2:'中',3:'较高'}[fields['Q']],reason=REASON_NAMES[fields['REASON']],
        age_ms=None if age==0xffffffff else age,support=fields['ANT'],
        target_bin=None if fields['BIN']==65535 else fields['BIN'],harmonic_conflict=bool(fields['HCON']),
        cost_ms=fields['COST'],max_cost_ms=fields['MAX'],heap_free=fields['HEAP'],
        min_heap_free=fields['MINHEAP'],stack_free=fields['STACK'],dropped=fields['DROP'])
