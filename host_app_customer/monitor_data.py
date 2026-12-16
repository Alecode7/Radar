"""Customer demo transport and playback for the RSP 1.1 six-pin port."""
from datetime import datetime
from pathlib import Path
from queue import Empty
from struct import unpack_from
import json
import sys
import time

import serial

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / 'w803_protocol_p2_fielddiag' / 'Host'
sys.path.insert(0, str(PROTOCOL))
from rsp_protocol import (FIELD_DIAG_BITS, IDS, ConnectionChanged, ProtocolError, SerialClient,
                          boot_status_decode, control_decode, decode, result_decode,
                          target_diagnostics_decode)

REPLAY = ROOT / 'w803_protocol_p2_fielddiag/logs/P1_COM9_20261203_211918_258740.jsonl'
POLL_S = 2.0
STALE_S = 6.0


def run_live(port, commands, cancel, send):
    """A single worker owns the port and executes only explicit control actions."""
    next_poll = 0.0
    next_target = 0.0
    target = None
    errors = 0
    try:
        with serial.Serial(port, 115200, timeout=.05, write_timeout=.5) as wire:
            client = SerialClient(wire)
            client.open_link()
            if cancel.is_set():
                return
            send('connected', port)
            supports_target = bool(client.capabilities & FIELD_DIAG_BITS['TARGET_DIAGNOSTICS'])
            while not cancel.is_set():
                try:
                    action = commands.get(timeout=min(.10, max(0, next_poll-time.monotonic())))
                except Empty:
                    action = None
                if cancel.is_set():
                    break
                if action:
                    try:
                        control_decode(client.exchange(IDS[action]))
                    except (ProtocolError, TimeoutError) as exc:
                        send('notice', f'操作未确认，请查看设备状态（{exc}）')
                    next_poll = 0
                if time.monotonic() < next_poll:
                    continue
                try:
                    boot = boot_status_decode(client.exchange(IDS['BOOT_STATUS'], scoped=False))
                    control = control_decode(client.exchange(IDS['CONTROL']))
                    snapshot = client.snapshot()
                    stamp = time.monotonic()
                    if client.boot != boot['boot_id'] or client.boot != control['boot_id']:
                        raise ConnectionChanged('设备已重新上电，请重新连接')
                    if snapshot['monitor_id'] != control['monitor_id']:
                        next_poll = stamp + .2
                        continue
                    errors = 0
                    if not cancel.is_set():
                        send('frame', (stamp, datetime.now(), client.boot, snapshot, control, boot, target))
                    next_poll = stamp + POLL_S
                    if supports_target and stamp >= next_target and not cancel.is_set():
                        target = None
                        try:
                            data = target_diagnostics_decode(client.exchange(IDS['TARGET_DIAGNOSTICS']))
                            acquired = time.monotonic()
                            if data['boot_id'] == client.boot:
                                target = acquired, data
                                send('target', target)
                        except (ProtocolError, TimeoutError):
                            send('target', None)
                        next_target = time.monotonic() + 3.0
                except TimeoutError:
                    errors += 1
                    send('gap', '暂未收到数据，正在重试连接内查询')
                    if errors >= 3:
                        raise TimeoutError('未收到设备应答，请检查六针接线后重新连接')
                    next_poll = time.monotonic() + .4
    except (OSError, ValueError, TimeoutError, ConnectionChanged, ProtocolError) as exc:
        if not cancel.is_set():
            send('error', str(exc))
    finally:
        send('closed', None)


def load_replay(path=REPLAY):
    """Read saved transaction replies. Pair each response to a logged request."""
    requests = {}
    samples = []
    control = boot = target = None
    first = None
    with path.open(encoding='utf-8') as log:
        for line in log:
            try:
                row = json.loads(line)
                direction = row.get('direction')
                if direction == 'TX':
                    req = decode(bytes.fromhex(row['hex']))
                    requests[req.id] = (req.sequence, req.body)
                    continue
                wall = datetime.fromisoformat(row['time'])
                if first is None:
                    first = wall
                stamp = (wall-first).total_seconds()
                if direction == 'TARGET_DIAGNOSTICS':
                    target = stamp, row
                    continue
                if direction != 'RX' or row['kind'] != 2:
                    continue
                ident = row['id']
                sequence, request = requests.get(ident, (None, b''))
                if sequence != row['sequence']:
                    continue
                body = bytes.fromhex(row['body'])
                if body[:4] != b'\0' * 4:
                    continue
                scoped = ident in (IDS['SNAPSHOT'], IDS['CONTROL'])
                if scoped and (len(request) < 8 or body[4:12] != request[:8]):
                    continue
                data = body[12 if scoped else 4:]
                if ident == IDS['BOOT_STATUS']:
                    boot = boot_status_decode(data)
                elif ident == IDS['CONTROL']:
                    control = control_decode(data)
                elif ident == IDS['SNAPSHOT'] and boot and control and len(data) == 72:
                    identity, monitor, faults = unpack_from('<QII', data)
                    if identity != boot['boot_id'] or identity != control['boot_id'] or monitor != control['monitor_id']:
                        continue
                    snapshot = result_decode(data[16:])
                    snapshot.update(monitor_id=monitor, device_faults=faults)
                    samples.append((stamp, wall, identity, snapshot, control, boot, target))
            except (ValueError, TypeError, KeyError):
                continue
    if not samples:
        raise ValueError('没有读到可回放的监测数据')
    return samples


def view_vital(snapshot, kind, elapsed=0):
    rate = snapshot[kind]
    state = snapshot[kind+'_state']
    base_age = snapshot[kind+'_age_ms']
    if snapshot['bed'] != 2 or rate is None or state not in (1, 2) or base_age == 0xffffffff:
        return None, 0, 0.0
    age = base_age/1000 + elapsed
    if kind == 'heart' and age >= 45:
        return None, 0, 0.0
    return rate, (2 if age > 10 else state), age