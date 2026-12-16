from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from p2_bridge import P2Bridge, line_hash
from phase_waveform import PhaseWaveformProcessor


def wrapped(payload):
    return f'W803_LINK: RX SEQ=1 KIND=3 LEN={len(payload)} HASH={line_hash(payload):08x} |{payload}'


def iq(n=1, ms=1000, gen=1, flags=3):
    return wrapped(f'HRIN V=27 N={n} GEN={gen} F={n} MS={ms} BIN=12 FLAGS={flags} BR=18 I0=100 Q0=-20 I1=-50 Q1=100 I2=200 Q2=10 ENQ=0')


def heart(**changes):
    fields = dict(GROUP=1, MODE=1, EPOCH=6, GEN=1, SRC_MS=1000,
        STATUS=1, COMMIT=1, CORE_BPM=65, REASON=13, Q=3,
        CORE_FRESH=1, HCON=0, CONF_MS=1000, COST_MS=2100,
        LAG_MS=2103, LIVE_AT_COMMIT=1, AGE_MS=2103)
    fields.update(changes)
    return 'W803_LINK: HEART ORIGIN=W803 ID=P1 '+' '.join(f'{k}={v}' for k,v in fields.items())


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.bridge = P2Bridge()

    def test_actual_fnv_vector_and_incomplete_wrapper_rejection(self):
        self.assertEqual(line_hash('hello'), 0x4f9f2cab)
        self.assertEqual(self.bridge.receive(iq()[:-1], 0)[0][0], 'error')
        self.assertEqual(self.bridge.accepted_iq, 0)

    def test_source_time_does_not_use_arrival_spacing(self):
        first = self.bridge.receive(iq(), 50)[-1][1][0]
        second = self.bridge.receive(iq(n=2, ms=1200), 53)[-1][1][0]
        self.assertAlmostEqual(second.timestamp-first.timestamp, .2)
        self.assertEqual(second.antenna_iq[0], (100,-20))

    def test_raw_duplicate_not_fed_and_duplicate_iq_rejected(self):
        self.bridge.receive(iq(), 0)
        self.assertEqual(self.bridge.receive(iq(), 1), [])
        self.assertEqual(self.bridge.receive(wrapped('HRRAW F=1 V=1'), 1), [])
        self.assertEqual((self.bridge.accepted_iq,self.bridge.duplicates), (1,1))

    def test_invalid_version_and_integer_overflow_never_publish(self):
        for payload in (iq().split('|',1)[1].replace('V=27','V=1'),
                        iq().split('|',1)[1].replace('I0=100','I0=32768'),
                        iq().split('|',1)[1].replace('FLAGS=3','FLAGS=9')):
            self.assertEqual(self.bridge.receive(wrapped(payload), 0)[0][0], 'error')
        self.assertEqual(self.bridge.accepted_iq,0)

    def test_source_clock_wrap_and_new_generation_segment(self):
        self.bridge.receive(iq(ms=0xffffff80),0)
        sample=self.bridge.receive(iq(n=2,ms=72),1)[-1][1][0]
        self.assertAlmostEqual(sample.timestamp,.2)
        self.assertEqual(self.bridge.receive(iq(n=1,ms=10,gen=2),2)[0][0],'reset')

    def test_backwards_sample_is_rejected(self):
        self.bridge.receive(iq(n=2,ms=1200),0)
        self.assertEqual(self.bridge.receive(iq(),1)[0][0],'error')
        self.assertEqual(self.bridge.last_n,2)

    def test_motion_and_invalid_samples_break_waveform(self):
        phase=PhaseWaveformProcessor()
        for n,flags in ((1,3),(2,7),(3,3),(4,0),(5,3)):
            sample=self.bridge.receive(iq(n=n,ms=1000+n*200,flags=flags),n)[-1][1][0]
            phase.add_sample(sample)
        self.assertEqual(len(phase.points),3)
        self.assertEqual(len(set(p.segment for p in phase.points)),3)

    def test_accepted_result_and_repeated_group_does_not_renew_age(self):
        self.bridge.receive(heart(),10)
        value=self.bridge.value(10)
        self.assertEqual(value.bpm,65)
        self.assertAlmostEqual(value.age_s,2.103)
        self.assertEqual(self.bridge.receive(heart(),15),[])
        self.assertAlmostEqual(self.bridge.value(15).age_s,7.103)

    def test_hold_same_confirmation_and_expiry(self):
        self.bridge.receive(heart(AGE_MS=0),0)
        self.bridge.receive(heart(GROUP=2,CORE_FRESH=0,AGE_MS=5000,SRC_MS=6000),5)
        self.assertTrue(self.bridge.value(5).held)
        self.assertAlmostEqual(self.bridge.value(5).age_s,5)
        self.assertIsNone(self.bridge.value(46))

    def test_rejected_or_canceled_results_do_not_display_core_bpm(self):
        for fields in (dict(COMMIT=0),dict(STATUS=-2),dict(LIVE_AT_COMMIT=0),
                       dict(CORE_BPM=-1,REASON=7,CONF_MS=0xffffffff,AGE_MS=0xffffffff)):
            with self.subTest(fields=fields):
                self.bridge.reset()
                self.bridge.receive(heart(),0)
                event=self.bridge.receive(heart(GROUP=2,**fields),1)
                self.assertFalse(event[0][1]['publishable'])
                self.assertIsNone(self.bridge.value(1))

    def test_old_epoch_or_source_generation_cannot_overwrite(self):
        self.bridge.receive(iq(gen=2),0)
        self.bridge.receive('W803_LINK: RXSTATE EPOCH=8 STATE=1',0)
        self.assertEqual(self.bridge.receive(heart(EPOCH=7,GEN=2),1),[])
        self.assertEqual(self.bridge.receive(heart(EPOCH=8,GEN=1),1),[])

    def test_stop_state_and_boot_invalidate_results(self):
        self.bridge.receive(heart(),0)
        self.bridge.receive('W803_LINK: RXSTATE EPOCH=7 STATE=3',1)
        self.assertIsNone(self.bridge.value(1))
        self.bridge.receive(heart(GROUP=2,EPOCH=7),2)
        self.bridge.receive('W803_LINK: BOOT ID=W803_PROTOCOL_P2_20261120',3)
        self.assertIsNone(self.bridge.value(3))


if __name__=='__main__':
    unittest.main()
