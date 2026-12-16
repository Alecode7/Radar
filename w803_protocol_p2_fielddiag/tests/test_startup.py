"""Actual P2 runtime startup policy and first-frame fault injection. No COM."""
from pathlib import Path
import ctypes as C
import re
import struct
import unittest
import test_runtime as runtime
from test_protocol import D
from rsp_protocol import IDS,Parser,encode,decode,boot_status_decode,boot_policy_decode,boot_policy_encode

R=runtime.R
R.rt_boot_mode.argtypes=[C.c_int];R.rt_auto.argtypes=[C.c_uint]
R.rt_resource.argtypes=[C.c_int]


class Device:
    def __init__(self,automatic=1,mode=0):
        self.init=R.rt_boot_mode(mode);R.rt_auto(automatic);self.sequence=0;self.token=0x1234567812345678
        self.frames=[]
    def collect(self):
        self.frames.extend(runtime.RuntimeTests.output(self))
    def step(self,now=None):
        if now is not None:R.rt_time(now)
        R.rt_step();self.collect()
    def query(self,name,extra=b'',scoped=True):
        self.sequence+=1;payload=(struct.pack('<Q',self.token) if scoped else b'')+extra
        request=encode(1,IDS[name],self.sequence,payload);R.rt_feed(request,len(request));self.step()
        matches=[f for f in self.frames if f.kind==2 and f.sequence==self.sequence and f.id==IDS[name]]
        assert len(matches)==1,(name,matches)
        f=matches[0];return struct.unpack_from('<H',f.body)[0],f.body[12 if scoped else 4:]
    def status(self):
        code,data=self.query('BOOT_STATUS',scoped=False);assert code==0;return boot_status_decode(data)
    def open(self):
        boot=self.status()['boot_id'];assert self.query('OPEN',struct.pack('<Q',boot))[0]==0
    def source_op(self,action):
        raw=R.rt_source();m=re.search(rb'mmwc pctl ([0-9a-f]{16}) (\d)',raw)
        assert m and int(m[2])==action,raw
        R.rt_clear_source();return m[1]
    def version(self,name='UART_RADAR_STARTUP_20261120_V30'):
        R.rt_line(('FW_VERIFY_VERSION='+name).encode(),1);self.step()
    def ack(self,action,running,frames=0,tested=15,passed=15,failed=0,clock=1,ret=0,api=True):
        op=self.source_op(action)
        suffix=f' BOOT_API=1 TESTED={tested} PASSED={passed} FAILED={failed} FRAMES={frames}' if api else ''
        R.rt_line(b'PCTL V=1 OP='+op+f' ACTION={action} RET={ret} RUN={running} MOUNT=0 HEIGHT=0 PITCH=0 CLOCK_OK={clock}{suffix}'.encode(),0)
        self.step()
    def ready(self):self.version();self.ack(2,0)
    def automatic_running(self):
        self.ready();self.ack(1,1);self.step(1000);self.ack(2,1,frames=5)
        assert self.status()['stage']==5


class StartupTests(unittest.TestCase):
    def tearDown(self):self.assertEqual(R.rt_lock_errors(),0)
    def test_local_checks_do_not_claim_radio_or_measurement_pass(self):
        d=Device();s=d.status()
        self.assertEqual(s['passed']&63,63);self.assertFalse(s['ready'])
        self.assertEqual(s['unsupported'],15<<10);self.assertEqual(s['warnings']&3,3)
        self.assertEqual(s['monitoring'],0);self.assertFalse(s['tested']&512)
    def test_auto_start_needs_no_host_session_but_real_first_frame(self):
        d=Device();d.ready();s=d.status()
        self.assertTrue(s['ready']);self.assertEqual(s['stage'],3);self.assertEqual(s['auto_state'],2)
        d.ack(1,1);self.assertEqual(d.status()['stage'],4)
        d.step(1000);d.ack(2,1,frames=1)
        s=d.status();self.assertEqual((s['stage'],s['monitoring'],s['frames']),(5,1,1));self.assertTrue(s['passed']&512)
    def test_no_person_is_not_a_startup_fault(self):
        d=Device();d.automatic_running();R.rt_line(b'SLEEP P=0 BED=0 A=0 BV=0 BR=0 SS=0',4);d.step()
        s=d.status();self.assertEqual((s['stage'],s['failed']),(5,0))
        d.open();code,data=d.query('SNAPSHOT');self.assertEqual(code,0);self.assertEqual(struct.unpack_from('<H',data,34)[0],65535)
    def test_manual_mode_is_ready_until_explicit_start(self):
        d=Device(automatic=0);d.ready();self.assertEqual(d.status()['stage'],2);self.assertEqual(R.rt_source(),b'')
        d.open();self.assertEqual(d.query('START')[0],0);d.ack(1,1);self.assertEqual(d.status()['monitoring'],1)
    def test_stop_does_not_trigger_automatic_restart(self):
        d=Device();d.automatic_running();d.open();d.query('STOP');d.ack(0,0)
        for now in (6000,12000):d.step(now);d.ack(2,0,frames=5)
        s=d.status();self.assertEqual((s['stage'],s['monitoring'],s['auto_state']),(6,0,3));self.assertEqual(R.rt_source(),b'')
        self.assertEqual(d.query('START')[0],0);d.ack(1,1,frames=5);self.assertEqual(d.status()['monitor_id'],2)
    def test_stop_before_source_is_ready_inhibits_auto(self):
        d=Device();d.open();d.query('STOP');R.rt_clear_source();d.ready()
        self.assertEqual(d.status()['stage'],6);self.assertEqual(R.rt_source(),b'')
    def test_source_timeout_does_not_issue_start(self):
        d=Device();d.step(30000);s=d.status()
        self.assertEqual((s['stage'],s['reason']),(7,7));self.assertTrue(s['failed']&64)
        self.assertNotRegex(R.rt_source(),rb'mmwc pctl [0-9a-f]{16} 1')
    def test_late_source_after_timeout_waits_for_explicit_start(self):
        d=Device();d.step(30100);R.rt_clear_source();d.ready()
        s=d.status();self.assertTrue(s['ready']);self.assertEqual(s['stage'],6);self.assertEqual(s['auto_state'],3)
        self.assertEqual(R.rt_source(),b'');d.open();self.assertEqual(d.query('START')[0],0)
        d.ack(1,1);self.assertTrue(d.status()['monitoring'])
    def test_old_radar_is_explicitly_incompatible(self):
        d=Device();d.version('UART_RADAR_PROTOCOL_20261120_V29');s=d.status()
        self.assertEqual((s['stage'],s['reason']),(7,8));self.assertFalse(s['monitoring'])
    def test_missing_boot_fields_and_reported_failure_block_auto(self):
        for fields in (dict(api=False),dict(failed=4,passed=11),dict(clock=0)):
            with self.subTest(fields=fields):
                d=Device();d.version();d.ack(2,0,**fields);s=d.status()
                self.assertEqual(s['stage'],7);self.assertFalse(s['monitoring']);self.assertFalse(s['ready'])
    def test_unverified_initialization_cannot_become_successful_start(self):
        d=Device();d.ready();d.ack(1,1,tested=3,passed=3)
        self.assertFalse(d.status()['monitoring']);self.assertFalse(d.status()['ready'])
    def test_unsupported_source_check_bits_are_not_accepted_as_pass(self):
        d=Device();d.version();d.ack(2,0,tested=0xffffffff,passed=0xffffffff)
        self.assertEqual(d.status()['stage'],7);self.assertFalse(d.status()['ready'])
    def test_incomplete_radar_initialization_waits(self):
        d=Device();d.version();d.ack(2,0,tested=3,passed=3)
        self.assertEqual(d.status()['stage'],1);self.assertEqual(d.status()['failed'],0)
        d.step(5000);d.ack(2,0);self.assertEqual(d.status()['stage'],3)
    def test_rng_and_storage_errors_are_not_factory_defaults(self):
        for mode,bit in ((1,8),(2,8),(4,16),(5,16),(6,32)):
            with self.subTest(mode=mode):
                d=Device(mode=mode);s=d.status();self.assertEqual(s['stage'],7);self.assertTrue(s['failed']&bit)
                self.assertFalse(s['monitoring']);self.assertFalse(s['ready'])
    def test_resource_failure_has_its_own_reason(self):
        d=Device();R.rt_resource(0);s=d.status();self.assertEqual((s['stage'],s['reason']),(7,1))
    def test_first_frame_timeout_stops_without_restarting(self):
        d=Device();d.ready();d.ack(1,1);d.step(5100);s=d.status()
        self.assertEqual((s['stage'],s['reason'],s['monitoring']),(7,12,0));self.assertTrue(s['failed']&512)
        d.ack(0,0);self.assertNotRegex(R.rt_source(),rb'mmwc pctl [0-9a-f]{16} 1')
    def test_cached_frame_counter_never_renews_sampling_health(self):
        d=Device();d.automatic_running()
        for now in (2000,3000,4000,5000):d.step(now);d.ack(2,1,frames=5)
        d.step(6100);s=d.status();self.assertEqual((s['stage'],s['reason'],s['monitoring']),(7,13,0))
    def test_start_timeout_is_not_retried_as_a_new_start(self):
        d=Device();d.ready();d.source_op(1);d.step(3100)
        self.assertEqual(d.status()['stage'],7);self.assertEqual(d.status()['reason'],10)
        d.step(5000);d.ack(2,0);self.assertEqual(d.status()['auto_state'],3);self.assertEqual(R.rt_source(),b'')
    def test_source_reset_after_running_requires_explicit_resume(self):
        d=Device();d.automatic_running();d.version();d.ack(2,0)
        s=d.status();self.assertFalse(s['monitoring']);self.assertEqual(s['auto_state'],3);self.assertEqual(R.rt_source(),b'')
    def test_frame_counter_uint32_wrap_is_a_valid_progress(self):
        d=Device();d.ready();d.ack(1,1,frames=0xfffffffe);d.step(1000);d.ack(2,1,frames=1)
        self.assertEqual(d.status()['stage'],5)
    def test_startup_notifications_exist_before_open(self):
        d=Device();d.step(200)
        pushes=[f for f in d.frames if f.kind==4 and f.id==IDS['BOOT_PUSH']]
        self.assertTrue(pushes);self.assertEqual(boot_status_decode(pushes[-1].body)['stage'],1)
    def test_policy_save_survives_reboot_and_keeps_legacy_config_separate(self):
        d=Device();d.open();code,data=d.query('BOOT_POLICY_GET');self.assertEqual(code,0)
        policy=boot_policy_decode(data[:16]);policy['automatic']=0
        code,data=d.query('BOOT_POLICY_SET',boot_policy_encode(policy));self.assertEqual(code,0)
        policy=boot_policy_decode(data[:16]);self.assertEqual(data[16],0)
        code,data=d.query('BOOT_POLICY_SAVE',struct.pack('<I',policy['revision']));self.assertEqual(code,0);self.assertEqual(data[16],1)
        self.assertEqual(d.status()['automatic'],1) # effective policy is frozen until reboot
        self.assertEqual(R.rt_reboot(),0);d.sequence=0;d.frames=[];d.open()
        self.assertEqual(boot_policy_decode(d.query('BOOT_POLICY_GET')[1][:16])['automatic'],0)
        d.ready();self.assertEqual(d.status()['stage'],2)
    def test_bad_policy_is_atomic_and_revision_checked(self):
        d=Device();d.open();before=d.query('BOOT_POLICY_GET')[1];policy=boot_policy_decode(before[:16])
        policy['automatic']=2;self.assertEqual(d.query('BOOT_POLICY_SET',boot_policy_encode(policy))[0],3)
        self.assertEqual(d.query('BOOT_POLICY_GET')[1],before)
        policy['automatic']=0;d.query('BOOT_POLICY_SET',boot_policy_encode(policy))
        self.assertEqual(d.query('BOOT_POLICY_SET',boot_policy_encode(policy))[0],6)


class BootPolicyStorageTests(unittest.TestCase):
    def setUp(self):
        D.board_reset();self.out=C.create_string_buffer(64);self.assertEqual(D.board_load(self.out),0)
        D.board_boot_load.argtypes=[C.c_void_p];D.board_boot_save.argtypes=[C.c_void_p]
        self.policy=dict(revision=1,automatic=1,source_timeout_ms=30000,frame_timeout_ms=5000)
        self.buf=C.create_string_buffer(16);self.assertEqual(D.board_boot_load(self.buf),0)
    def test_policy_all_32_interrupted_write_positions(self):
        for cut in range(32):
            D.board_reset();D.board_load(self.out);D.board_boot_load(self.buf)
            self.assertEqual(D.board_boot_save(boot_policy_encode(self.policy)),1)
            D.board_failure(cut)
            self.assertEqual(D.board_boot_save(boot_policy_encode(dict(self.policy,revision=2,automatic=0))),0)
            self.assertEqual(D.board_boot_load(self.buf),1);self.assertEqual(boot_policy_decode(self.buf.raw),self.policy)
    def test_policy_all_256_single_bit_corruptions(self):
        D.board_boot_save(boot_policy_encode(self.policy));D.board_boot_save(boot_policy_encode(dict(self.policy,revision=2,automatic=0)))
        record=C.create_string_buffer(80);self.assertEqual(D.board_record(2,record),32);latest=record.raw[:32]
        for bit in range(256):
            bad=bytearray(latest);bad[bit//8]^=1<<(bit%8);D.board_inject(2,bytes(bad),32)
            self.assertEqual(D.board_boot_load(self.buf),1);self.assertEqual(boot_policy_decode(self.buf.raw),self.policy)
    def test_two_bad_policy_slots_do_not_silently_enable_auto(self):
        D.board_inject(2,b'X'*32,32);D.board_inject(3,b'Y'*32,32)
        self.assertEqual(D.board_boot_load(self.buf),-2);self.assertEqual(D.board_writes(),0)


if __name__=='__main__':unittest.main()
