"""Additive wire semantics: exercise real C, independent Python decoding."""
import ctypes as C
import struct
import unittest
from test_protocol import Server, D, Callback
from test_mcu_client import Pair
from rsp_protocol import IDS, encode, decode, crc, result_decode, result_v2_decode, rule_support_decode, diagnostics_decode, ConnectionChanged, Parser


class SemanticsV3(unittest.TestCase):
    def server(self):
        s = Server(); s.open(); return s

    def pushes(self, s):
        out = C.create_string_buffer(256); frames = []
        for _ in range(40):
            n = D.p1_push(s.state, out, 256, s.now)
            if not n: return frames
            frames.append(decode(out.raw[:n]))
        self.fail('push loop did not drain')

    def test_default_thresholds_report_range_unavailable_not_normal(self):
        s = self.server(); data = rule_support_decode(s.request('RULE_SUPPORT')[1])
        self.assertEqual((data['boot_id'], data['enabled'], data['supported'], data['unsupported']), (s.boot, 255, 240, 15))
        self.assertEqual(data['reasons'], [1,1,1,1,0,0,0,0])
        s.start(); s.sleep(); s.heart(70); s.tick(0)
        self.assertEqual(s.alerts()['unknown'] & 15, 15)

    def test_strict_threshold_endpoints_and_configuration_revision(self):
        for values, mask in [({'br_low':120,'br_high':240,'hr_low':480,'hr_high':1200},240),
                             ({'br_low':121,'br_high':239,'hr_low':481,'hr_high':1199},255)]:
            s = self.server(); s.set_config(**values)
            data = rule_support_decode(s.request('RULE_SUPPORT')[1])
            self.assertEqual(data['supported'],mask); self.assertEqual(data['revision'],s.config()['revision'])
        s.set_config(enabled=0)
        self.assertEqual(rule_support_decode(s.request('RULE_SUPPORT')[1])['unsupported'],0)

    def test_new_push_identity_and_old_push_layout(self):
        for mask, id, size in [(1,'RESULT_PUSH',56),(4,'RESULT_V2',80)]:
            s = self.server(); s.request('STREAM',struct.pack('<I',mask)); s.start(); s.sleep(); s.heart(70)
            s.tick(200); frames = self.pushes(s); f = next(f for f in frames if f.id==IDS[id])
            self.assertEqual(len(f.body),size)
            result = result_decode(f.body) if mask==1 else result_v2_decode(f.body,s.boot,s.token,1)
            self.assertEqual(result['heart'],70); self.assertEqual(result['heart_sequence'],1)
            if mask==4:
                for boot,token,monitor in [(s.boot+1,s.token,1),(s.boot,s.token+1,1),(s.boot,s.token,2)]:
                    with self.assertRaises(ConnectionChanged): result_v2_decode(f.body,boot,token,monitor)

    def test_subscription_requires_one_explicit_result_layout(self):
        s = self.server()
        for mask in (0,1,2,3,4,6): self.assertEqual(s.request('STREAM',struct.pack('<I',mask))[0],0)
        for mask in (5,7,8): self.assertEqual(s.request('STREAM',struct.pack('<I',mask))[0],3)

    def test_state_change_push_precedes_period_and_preserves_age(self):
        s = self.server(); s.request('STREAM',struct.pack('<I',4)); s.start(); s.sleep(); s.heart(70)
        s.tick(200); self.pushes(s)
        s.tick(400); s.sleep(motion=1)
        frames = self.pushes(s); f = next(f for f in frames if f.id==IDS['RESULT_V2'])
        r = result_v2_decode(f.body,s.boot,s.token,1)
        self.assertEqual((r['motion'],r['heart_age_ms'],r['heart_sequence']),(2,400,1))
        s.tick(700); self.assertFalse(any(f.id==IDS['RESULT_V2'] for f in self.pushes(s)))
        s.tick(2400); self.assertTrue(any(f.id==IDS['RESULT_V2'] for f in self.pushes(s)))

    def test_stale_transition_sends_unknown_then_bed_return_is_reported(self):
        s = self.server(); s.request('STREAM',struct.pack('<I',4)); s.start(); s.sleep()
        s.tick(200); self.pushes(s); s.tick(6100)
        f = next(f for f in self.pushes(s) if f.id==IDS['RESULT_V2'])
        self.assertEqual(result_v2_decode(f.body,s.boot,s.token,1)['bed'],0)
        s.tick(6400); s.sleep(bed=0)
        f = next(f for f in self.pushes(s) if f.id==IDS['RESULT_V2'])
        self.assertEqual(result_v2_decode(f.body,s.boot,s.token,1)['bed'],1)

    def test_diagnostics_never_invent_unobserved_algorithm_outcome(self):
        s = self.server(); r = diagnostics_decode(s.request('DIAGNOSTICS')[1])
        self.assertEqual((r['boot_id'],r['mode'],r['flags'],r['reason']),(s.boot,1,0,0xffffffff))
        self.assertEqual(r['algorithm_id'],'HR_R1_DOUBLE')

    def test_open_replay_is_identical_without_resetting_later_state(self):
        s = Server(); request,reply = s.request('OPEN',struct.pack('<Q',s.boot),raw=True)
        s.tick(1000); self.assertEqual(s.handle(request),reply)
        s.start(); s.sleep(); s.heart(70)
        self.assertEqual(s.handle(request),reply); self.assertEqual(s.snapshot()['heart'],70)
        # Same token and sequence cannot upgrade a read-only OPEN.
        ro = Server(); ro.open(False)
        conflict = encode(1,IDS['OPEN'],ro.seq,struct.pack('<QQ',ro.token,ro.boot))
        self.assertEqual(struct.unpack_from('<H',decode(ro.handle(conflict)).body)[0],6)
        self.assertEqual(ro.request('START')[0],12)

    def test_reserved_kind_is_rejected_and_stream_recovers(self):
        valid = encode(1,IDS['IDENTITY'],100); bad = bytearray(valid); bad[4]=3
        struct.pack_into('<H',bad,len(bad)-2,crc(bad[2:-2]))
        with self.assertRaises(ValueError): encode(3,IDS['IDENTITY'],100)
        with self.assertRaises(ValueError): decode(bytes(bad))
        s = self.server(); self.assertEqual(s.handle(bytes(bad)),b'')
        self.assertEqual([f.sequence for f in Parser().feed(bytes(bad)+valid,0)],[100])
        parser=C.create_string_buffer(300); seen=[]
        @Callback
        def received(p,n,_): seen.append(C.string_at(p,n))
        D.p1_parser_init(parser); stream=bytes(bad)+valid
        D.p1_parser_feed(parser,stream,len(stream),0,received,None)
        self.assertEqual(seen,[valid])

    def test_native_client_uses_bound_push_as_query_notification_only(self):
        p = Pair(); p.open(); query = p.poll(); p.roundtrip(query); before = p.result()
        token = struct.unpack('<Q',decode(query).body)[0]; boot = p.server.boot
        payload = struct.pack('<QQII',boot,token,0,0)+bytes(56)
        p.feed(encode(4,IDS['RESULT_V2'],4,payload),100)
        self.assertTrue(p.poll(100)); self.assertEqual(p.result(),before)


if __name__=='__main__': unittest.main()
