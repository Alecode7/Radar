"""Device-estimated display values; never compute HR or renew held samples."""
from dataclasses import dataclass

U32=0xffffffff


@dataclass(frozen=True)
class DisplaySample:
    sequence:int
    generation:int
    report_ms:int
    confirm_ms:int
    bpm:int
    state:int
    kind:int
    age_ms:int
    quality:int
    harmonic:bool


def parse_display_line(line):
    if not line.startswith('HRSHOW '):return None
    values={}
    for token in line.split()[1:]:
        if token.count('=')!=1:return None
        k,v=token.split('=')
        if k in values or not v or not v.isascii() or not v.isdecimal():return None
        values[k]=int(v)
    required={'V','SEQ','GEN','MS','CONF','BPM','STATE','KIND','AGE','Q','HCON'}
    if set(values)!=required or any(not 0<=v<=U32 for v in values.values()):return None
    f=values
    if f['V']!=1 or f['STATE'] not in (0,1,2) or f['KIND'] not in (0,1,2) or f['Q']>3 or f['HCON']>1:return None
    if not f['GEN']:return None
    if f['STATE']==0:
        if f['BPM'] or f['KIND'] or f['SEQ'] or f['Q'] or f['AGE']!=U32:return None
    else:
        if not f['SEQ'] or not 48<=f['BPM']<=120 or not f['KIND'] or f['AGE']==U32:return None
        if f['STATE']==1 and f['AGE']>10000:return None
        if f['AGE']!=U32-1 and ((f['MS']-f['CONF'])&U32)!=f['AGE']:return None
        if f['STATE']==2 and f['AGE']<=10000:return None
    return DisplaySample(f['SEQ'],f['GEN'],f['MS'],f['CONF'],f['BPM'],f['STATE'],f['KIND'],f['AGE'],f['Q'],bool(f['HCON']))


class DisplayStore:
    def __init__(self):self.clear()
    def clear(self):self.sample=None;self.confirm_at=None
    def observe(self,line,now):
        sample=parse_display_line(line)
        if sample is None:return False
        previous=self.sample
        if previous is not None:
            if sample.generation==previous.generation:
                if ((sample.report_ms-previous.report_ms)&U32)>0x7fffffff:return False
                if sample.state and ((sample.sequence-previous.sequence)&U32)>0x7fffffff:return False
                if sample.sequence==previous.sequence and sample.state:
                    if (sample.confirm_ms,sample.bpm,sample.kind)!=(previous.confirm_ms,previous.bpm,previous.kind):return False
            elif ((sample.generation-previous.generation)&U32)>0x7fffffff:return False
        same=previous is not None and (sample.generation,sample.sequence)==(previous.generation,previous.sequence)
        if sample.state:
            epoch=now-sample.age_ms/1000
            self.confirm_at=min(self.confirm_at,epoch) if same and self.confirm_at is not None else epoch
        else:self.confirm_at=None
        self.sample=sample
        return True
    def value(self,now):
        if self.sample is None or not self.sample.state or self.confirm_at is None:return None
        age=max(0.,now-self.confirm_at)
        return self.sample,age,age>10
