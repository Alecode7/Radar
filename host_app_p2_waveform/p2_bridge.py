"""Decode the existing P2 UART02 debug stream. No estimation or serial IO."""
from dataclasses import dataclass
import re

from heart_rate import HeartRawSample
from device_heart import REASON_NAMES

U32 = 0xffffffff
ALLOWED_COMMANDS = frozenset(('link start', 'link stop', 'link status',
                              'link trace on', 'link trace off'))
WRAPPER = re.compile(r'^RX SEQ=(\d+) KIND=(\d+) LEN=(\d+) HASH=([0-9a-fA-F]{8}) \|(.*)$')


def line_hash(text):
    value = 2166136261
    for byte in text.encode('ascii'):
        value = ((value ^ byte) * 16777619) & U32
    return value


def numbers(text):
    result = {}
    for word in text.split()[1:]:
        if '=' not in word:
            continue
        key, value = word.split('=', 1)
        if key in result:
            raise ValueError('重复字段 '+key)
        if re.fullmatch(r'-?\d+', value, flags=re.ASCII):
            result[key] = int(value)
        else:
            # IDs and hex hashes are metadata, never numerical measurements.
            result[key] = value
    return result


def require(values, names, signed=()):
    for key in names:
        value = values.get(key)
        low, high = (-32768, 32767) if key in signed else (0, U32)
        if not isinstance(value, int) or not low <= value <= high:
            raise ValueError('缺失或越界字段 '+key)


@dataclass(frozen=True)
class HeartValue:
    bpm: int
    age_s: float
    held: bool
    quality: int
    harmonic: bool


class P2Bridge:
    def __init__(self):
        self.reset()

    def reset(self):
        self.generation = None
        self.last_ms = self.last_n = self.last_frame = None
        self.sample_time = None
        self.epoch = None
        self.group = None
        self.heart = None
        self.confirm_at = None
        self.reason = '等待W803计算结果'
        self.accepted_iq = self.duplicates = self.bad = 0

    def clear_heart(self, reason):
        self.heart = None
        self.confirm_at = None
        self.reason = reason

    def receive(self, line, now):
        """Return (kind, payload) events; malformed input never publishes data."""
        try:
            return self._receive(line, now)
        except (ValueError, UnicodeError) as error:
            self.bad += 1
            return [('error', str(error))]

    def _receive(self, line, now):
        if 'W803_LINK: ' not in line:
            return []
        text = line.split('W803_LINK: ', 1)[1]
        if text.startswith('RX '):
            match = WRAPPER.fullmatch(text)
            if match is None:
                raise ValueError('不完整的W803转发行')
            payload = match[5]
            if len(payload.encode('ascii')) != int(match[3]) or line_hash(payload) != int(match[4], 16):
                raise ValueError('W803转发行长度或HASH不匹配')
            if payload.startswith('HRIN '):
                return self._iq(payload, now)
            if 'FW_VERIFY_VERSION=' in payload:
                self.generation = self.last_ms = self.last_n = self.last_frame = None
                self.sample_time = self.epoch = self.group = None
                self.clear_heart('雷达重新就绪，等待新数据')
                return [('reset', '雷达启动/源版本通知'), ('version', payload.split('FW_VERIFY_VERSION=', 1)[1])]
            if payload.startswith('SLEEP '):
                return [('sleep', payload)]
            # HRRAW duplicates HRIN's IQ, but lacks its source time. It is
            # retained in the raw log without feeding a second waveform point.
            return []
        if text.startswith('BOOT '):
            self.reset()
            return [('reset', 'W803重新启动'), ('boot', text)]
        if text.startswith('RXSTATE '):
            values = numbers(text)
            require(values, ('EPOCH', 'STATE'))
            if self.epoch != values['EPOCH']:
                self.clear_heart('输入状态已变化，等待当前心率')
                self.epoch = values['EPOCH']
            if values['STATE'] != 1:
                self.clear_heart('已停止或当前无可用在床输入')
            return [('rxstate', values)]
        if text.startswith('HEART '):
            return self._heart(text, now)
        if text.startswith(('STATUS ', 'HEARTSTAT ', 'TRACE ', 'REQUEST ', 'ERROR ', 'HELP ', 'READY ')):
            return [('status', text)]
        return []

    def _iq(self, line, now):
        v = numbers(line)
        signed = ('I0', 'Q0', 'I1', 'Q1', 'I2', 'Q2')
        require(v, ('V', 'N', 'GEN', 'F', 'MS', 'BIN', 'FLAGS', 'BR', 'ENQ')+signed, signed)
        if v['V'] != 27 or not v['GEN'] or v['BIN'] > 65535 or v['FLAGS'] > 7 or v['BR'] > 255 or v['ENQ'] > 1:
            raise ValueError('不是支持的V27三天线IQ数据')
        events = []
        if self.generation != v['GEN']:
            self.generation = v['GEN']
            self.last_ms = self.last_n = self.last_frame = None
            self.sample_time = None
            self.clear_heart('源采样代号变化，等待当前心率')
            events.append(('reset', '源采样代号变化'))
        if self.last_n is not None:
            delta_n = (v['N']-self.last_n) & U32
            if not delta_n:
                self.duplicates += 1
                return events
            delta_ms = (v['MS']-self.last_ms) & U32
            delta_frame = (v['F']-self.last_frame) & U32
            if delta_n >= 0x80000000 or not 0 < delta_ms < 0x80000000 or not 0 < delta_frame < 0x80000000:
                raise ValueError('旧序号或回退的源采样时间')
            self.sample_time += delta_ms/1000
        else:
            self.sample_time = now
        self.last_n, self.last_ms, self.last_frame = v['N'], v['MS'], v['F']
        self.accepted_iq += 1
        flags = v['FLAGS']
        antenna_iq = tuple((v['I'+str(i)], v['Q'+str(i)]) for i in range(3))
        selected = max(range(3), key=lambda i: sum(part*part for part in antenna_iq[i]))
        sample = HeartRawSample(timestamp=self.sample_time, frame=v['F'], valid=bool(flags & 1),
            active=bool(flags & 4), in_bed=bool(flags & 2), target_bin=v['BIN'],
            selected_antenna=selected, antenna_iq=antenna_iq, sample_rate_hz=5)
        events.append(('iq', (sample, v)))
        return events

    def _heart(self, text, now):
        v = numbers(text)
        keys = ('GROUP', 'MODE', 'EPOCH', 'GEN', 'SRC_MS', 'COMMIT',
                'REASON', 'Q', 'CORE_FRESH', 'HCON', 'CONF_MS', 'COST_MS',
                'LAG_MS', 'LIVE_AT_COMMIT', 'AGE_MS')
        require(v, keys)
        if not isinstance(v.get('STATUS'), int) or not -2 <= v['STATUS'] <= 1:
            raise ValueError('缺失或越界字段 STATUS')
        bpm = v.get('CORE_BPM')
        if not isinstance(bpm, int) or not -1 <= bpm <= 120 or v['Q'] > 3 or any(v[k] not in (0, 1) for k in ('MODE', 'COMMIT', 'CORE_FRESH', 'HCON', 'LIVE_AT_COMMIT')):
            raise ValueError('不完整的W803心率结果')
        if self.group is not None and ((v['GROUP']-self.group) & U32) >= 0x80000000:
            return []
        if self.group == v['GROUP']:
            return []
        if self.epoch is not None and ((v['EPOCH']-self.epoch) & U32) >= 0x80000000:
            return []
        if self.generation is not None and self.generation != v['GEN']:
            return []
        self.group = v['GROUP']
        if self.epoch != v['EPOCH']:
            self.clear_heart('等待当前输入代号心率')
            self.epoch = v['EPOCH']
        self.reason = REASON_NAMES.get(v['REASON'], '原因码 '+str(v['REASON']))
        good = v['STATUS'] == 1 and v['COMMIT'] == 1 and v['LIVE_AT_COMMIT'] == 1 and 48 <= bpm <= 120 and v['AGE_MS'] != U32 and v['CONF_MS'] != U32
        if good:
            age = v['AGE_MS']/1000
            # A later source sample is a conservative lower bound on age when
            # the diagnostic output task delivered this result late.
            if self.last_ms is not None:
                delta = (self.last_ms-v['CONF_MS']) & U32
                if delta < 0x80000000:
                    age = max(age, delta/1000)
            epoch = now-age
            identity = (v['EPOCH'], v['CONF_MS'])
            if self.heart and (self.heart['EPOCH'], self.heart['CONF_MS']) == identity:
                epoch = min(epoch, self.confirm_at)
            self.confirm_at, self.heart = epoch, v
        else:
            self.heart = self.confirm_at = None
        return [('heart', dict(v, publishable=good))]

    def value(self, now):
        if self.heart is None or self.confirm_at is None:
            return None
        age = max(0., now-self.confirm_at)
        if age > 45:
            return None
        v = self.heart
        return HeartValue(v['CORE_BPM'], age, not v['CORE_FRESH'] or age > 10,
                          v['Q'], bool(v['HCON']))
