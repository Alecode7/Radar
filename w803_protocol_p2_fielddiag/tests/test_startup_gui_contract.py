"""P2 C startup state -> actual protocol reply -> actual Tk display.

Real COM, board Flash and physical reset are never used. Native C fault
injection verifies state/reporting; it does not certify actual hardware.
"""
from pathlib import Path
import struct
import sys
import tkinter as tk
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'Host'))
from test_startup import Device,R
from rsp_protocol import IDS,SerialClient,boot_status_decode,encode,result_decode
import protocol_gui as gui

EVIDENCE=[]


class StartupGuiContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.block_serial=patch.object(gui.serial,'Serial',side_effect=AssertionError('Real COM forbidden'))
        cls.no_ports=patch.object(gui.list_ports,'comports',return_value=[])
        cls.block_serial.start();cls.no_ports.start()
        cls.window=tk.Tk();cls.window.withdraw();cls.panel=gui.Panel(cls.window)

    @classmethod
    def tearDownClass(cls):
        for timer in cls.window.tk.call('after','info'):cls.window.after_cancel(timer)
        cls.window.destroy();cls.no_ports.stop();cls.block_serial.stop()

    def setUp(self):
        while not self.panel.messages.empty():self.panel.messages.get_nowait()
        self.panel.snapshot=None

    def tearDown(self):
        self.assertEqual(R.rt_lock_errors(),0)
        for timer in self.window.tk.call('after','info'):self.window.after_cancel(timer)

    def display(self,state,wire=None):
        self.panel.messages.put(('boot',state));self.panel.update()
        record=dict(case=self.id().rsplit('.',1)[-1],state=dict(state),
            summary=self.panel.boot_summary.get(),details=self.panel.boot_text.get('1.0','end').strip(),
            reply_hex=wire.hex() if wire else None)
        EVIDENCE.append(record)
        return record

    def observe(self,device):
        state=device.status()
        frame=next(f for f in reversed(device.frames) if f.kind==2 and f.id==0x0103 and f.sequence==device.sequence)
        self.assertEqual(len(frame.body),100) # documented 4-byte prefix + 96 body
        self.assertEqual(struct.unpack_from('<HH',frame.body),(0,0))
        body=frame.body[4:]
        # Independent literal offsets from D0.9, separate from Python decoder.
        self.assertEqual(body[20],state['stage'])
        self.assertEqual(struct.unpack_from('<H',body,26)[0],state['reason'])
        self.assertEqual(struct.unpack_from('<I',body,44)[0],state['passed'])
        self.assertEqual(struct.unpack_from('<I',body,48)[0],state['failed'])
        self.assertEqual(struct.unpack_from('<I',body,76)[0],state['frames'])
        self.assertEqual(struct.unpack_from('<Q',body)[0],state['boot_id'])
        return state,self.display(state,encode(frame.kind,frame.id,frame.sequence,frame.body))

    def test_waiting_source_is_not_reported_as_all_passed(self):
        d=Device();d.step();state,view=self.observe(d)
        self.assertEqual(state['stage'],1)
        self.assertIn('等待雷达就绪',view['summary'])
        self.assertIn('任务与本地资源：通过',view['details'])
        self.assertIn('雷达通信：尚未执行',view['details'])

    def test_start_ack_cannot_replace_real_new_frame(self):
        d=Device();d.ready();state,view=self.observe(d)
        self.assertEqual(state['stage'],3);self.assertIn('正在应用设置或启动',view['summary'])
        d.ack(1,1);state,view=self.observe(d)
        self.assertEqual(state['stage'],4)
        self.assertIn('等待新采样帧',view['summary'])
        self.assertFalse(state['passed']&512)
        d.step(1000);d.ack(2,1,frames=1);state,view=self.observe(d)
        self.assertEqual(state['stage'],5)
        self.assertIn('采样运行中',view['summary'])
        self.assertIn('新采样帧：通过',view['details'])

    def test_manual_mode_displays_ready_without_automatic_start(self):
        d=Device(automatic=0);d.ready();state,view=self.observe(d)
        self.assertEqual(state['stage'],2)
        self.assertIn('初始化就绪',view['summary'])
        self.assertIn('自动策略：关闭',view['summary'])
        self.assertEqual(R.rt_source(),b'')

    def test_empty_room_can_pass_startup_without_heart_value(self):
        d=Device();d.automatic_running();R.rt_line(b'SLEEP P=0 BED=0 A=0 BV=0 BR=0 SS=0',4);d.step()
        state,view=self.observe(d);d.open();code,body=d.query('SNAPSHOT')
        self.assertEqual(code,0)
        snapshot=result_decode(body[16:]);snapshot['device_faults']=struct.unpack_from('<I',body,12)[0]
        self.panel.messages.put(('snapshot',snapshot));self.panel.update()
        self.assertEqual(state['stage'],5);self.assertEqual(state['failed'],0)
        self.assertIn('采样运行中',view['summary'])
        self.assertIn('心率：—',self.panel.value.get())

    def test_stop_displays_stopped_and_removes_sampling_requirement(self):
        d=Device();d.automatic_running();d.open();d.query('STOP');d.ack(0,0)
        state,view=self.observe(d)
        self.assertEqual((state['stage'],state['monitoring'],state['auto_state']),(6,0,3))
        self.assertIn('已停止',view['summary'])
        self.assertIn('本次已抑制',view['summary'])
        self.assertFalse(state['failed']&512)

    def test_source_wait_timeout_displays_actual_fault(self):
        d=Device();d.step(30000);state,view=self.observe(d)
        self.assertEqual((state['stage'],state['reason']),(7,7))
        self.assertIn('等待雷达超时',view['summary'])
        self.assertIn('雷达通信：失败',view['details'])

    def test_missing_first_frame_displays_sampling_failure(self):
        d=Device();d.ready();d.ack(1,1);d.step(5100);state,view=self.observe(d)
        self.assertEqual(state['reason'],12)
        self.assertIn('启动后没有新采样帧',view['summary'])
        self.assertIn('新采样帧：失败',view['details'])

    def test_repeated_counter_cannot_keep_running_status_alive(self):
        d=Device();d.automatic_running()
        for now in (2000,3000,4000,5000):d.step(now);d.ack(2,1,frames=5)
        d.step(6100);state,view=self.observe(d)
        self.assertEqual((state['stage'],state['reason']),(7,13))
        self.assertIn('运行中采样停滞',view['summary'])

    def test_incompatible_radar_version_is_not_ready(self):
        d=Device();d.version('UART_RADAR_PROTOCOL_20261120_V29');state,view=self.observe(d)
        self.assertFalse(state['ready'])
        self.assertIn('雷达版本或启动接口不匹配',view['summary'])

    def test_partial_initialization_is_not_a_pass(self):
        d=Device();d.version();d.ack(2,0,tested=3,passed=3);state,view=self.observe(d)
        self.assertFalse(state['ready'])
        self.assertIn('雷达基础初始化：尚未执行',view['details'])

    def test_rng_storage_and_resource_failures_have_specific_labels(self):
        for mode,label in ((1,'启动随机身份：失败'),(5,'业务配置：失败')):
            with self.subTest(mode=mode):
                d=Device(mode=mode);state,view=self.observe(d)
                self.assertEqual(state['stage'],7);self.assertIn(label,view['details'])
        d=Device();R.rt_resource(0);state,view=self.observe(d)
        self.assertEqual(state['stage'],7)
        self.assertIn('任务与本地资源：失败',view['details'])

    def test_source_restart_does_not_silently_resume(self):
        d=Device();d.automatic_running();d.version();d.ack(2,0);state,view=self.observe(d)
        self.assertFalse(state['monitoring'])
        self.assertEqual(state['auto_state'],3)
        self.assertIn('已停止',view['summary'])

    def test_unsupported_hardware_bist_is_explicit(self):
        d=Device();d.automatic_running();state,view=self.observe(d)
        self.assertEqual(state['unsupported'],0x3c00)
        self.assertIn('全面RAM测试、全面Flash测试、供电电压测量、射频性能BIST：未支持',view['details'])

    def test_disconnect_invalidates_current_claim_and_measurements(self):
        d=Device();d.automatic_running();self.observe(d)
        self.panel.messages.put(('clear',None));self.panel.update()
        self.assertIn('通信已断开',self.panel.boot_summary.get())
        self.assertIn('仅保留上次记录',self.panel.boot_summary.get())
        self.assertIn('未知',self.panel.control.get())
        self.assertIsNone(self.panel.snapshot)

    def test_corrupt_running_claim_is_ignored_before_valid_fault_reply(self):
        d=Device();d.step(30000);state=d.status()
        frame=next(f for f in d.frames if f.kind==2 and f.id==0x0103 and f.sequence==1)
        good=encode(frame.kind,frame.id,frame.sequence,frame.body)
        bad=bytearray(good);bad[14+4+20]=5 # fake running without fixing CRC
        seen=[]
        class Port:
            def __init__(self):self.rx=bytearray()
            def write(self,request):self.rx.extend(bytes(bad)+good);return len(request)
            def read(self,n):result=bytes(self.rx[:7]);del self.rx[:7];return result
        client=SerialClient(Port(),seen.append)
        payload=client.exchange(0x0103,scoped=False)
        self.assertEqual(len(seen),1)
        self.assertGreater(client.parser.errors,0)
        decoded=boot_status_decode(payload);view=self.display(decoded,good)
        self.assertEqual(decoded['stage'],7)
        self.assertIn('等待雷达超时',view['summary'])
        self.assertNotIn('采样运行中',view['summary'])

    def test_boot_body_length_is_strict(self):
        for length in (0,95,97,100):
            with self.subTest(length=length):
                with self.assertRaises(ValueError):boot_status_decode(bytes(length))


if __name__=='__main__':unittest.main()
