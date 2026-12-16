"""Exercise the new read-only commands against the compiled C protocol."""
import ctypes as C
import struct
import unittest
from test_protocol import D, Server
from rsp_protocol import FIELD_DIAG_BITS, firmware_info_decode, target_diagnostics_decode

D.p1_target_observation.argtypes=[C.c_void_p,C.c_char_p,C.c_uint32]
D.p1_target_observation.restype=C.c_int
D.p1_motion_observation.argtypes=[C.c_void_p,C.c_uint]
D.p1_motion_observation.restype=None
D.p1_radar_identity.argtypes=[C.c_void_p,C.c_char_p,C.c_size_t,C.c_uint,C.c_int,C.c_uint32]
D.p1_radar_identity.restype=C.c_int

RADAR_ID=b'UART_RADAR_STARTUP_20261120_V30_CALREF_DIAG_20261203'

class FieldDiagnostics(unittest.TestCase):
    def setUp(self):
        self.server=Server()
        self.server.open()
        self.server.start()
        self.server.sleep()

    def target(self):
        rc,body=self.server.request('TARGET_DIAGNOSTICS')
        self.assertEqual(rc,0)
        return target_diagnostics_decode(body)

    def version(self):
        rc,body=self.server.request('FIRMWARE_INFO')
        self.assertEqual(rc,0)
        return firmware_info_decode(body)

    def target_line(self,message):
        return D.p1_target_observation(self.server.state,message,self.server.now)

    def record_version(self,confirmed,calibration=0,identifier=RADAR_ID):
        return D.p1_radar_identity(self.server.state,identifier,len(identifier),calibration,confirmed,self.server.now)

    def test_capabilities_and_read_only_session(self):
        _,caps=self.server.request('CAPS',scoped=False)
        bitmap=struct.unpack_from('<I',caps,4)[0]
        self.assertEqual(bitmap & sum(FIELD_DIAG_BITS.values()),sum(FIELD_DIAG_BITS.values()))
        second=Server(); second.open(write=False)
        for name in FIELD_DIAG_BITS:
            self.assertEqual(second.request(name)[0],0)
            self.assertEqual(second.request(name,b'x')[0],2)
        self.assertEqual(second.request('START')[0],12)

    def test_fresh_target_coordinates_motion_and_inside(self):
        self.assertEqual(self.target_line(b'TARGET V=1 X=-28 Y=102 Z=-5 N=13 SRC=MICRO IN=1'),1)
        D.p1_motion_observation(self.server.state,27)
        self.server.tick(250)
        t=self.target()
        self.assertEqual((t['flags'],t['source'],t['zone'],t['motion_index'],t['points']),(7,1,2,27,13))
        self.assertEqual((t['x_cm'],t['y_cm'],t['z_cm'],t['target_age_ms'],t['motion_age_ms']),(-28,102,-5,250,250))
        self.assertEqual(self.target_line(b'TARGET V=1 X=75 Y=95 Z=5 N=2 SRC=MOTION IN=0'),1)
        self.assertEqual((self.target()['source'],self.target()['zone']),(2,1))

    def test_legacy_target_no_target_and_expiry(self):
        self.assertEqual(self.target_line(b'TARGET V=1 X=13 Y=87 Z=5 N=2 SRC=MOTION'),1)
        self.assertEqual((self.target()['flags'],self.target()['zone']),(5,0))
        self.assertEqual(self.target_line(b'TARGET V=0'),1)
        self.assertEqual((self.target()['flags'],self.target()['source']),(4,0))
        D.p1_motion_observation(self.server.state,48)
        self.server.tick(2500)
        t=self.target()
        self.assertEqual((t['flags'],t['motion_index'],t['target_age_ms'],t['motion_age_ms']),(0,255,0xffffffff,0xffffffff))

    def test_input_epoch_stop_and_invalid_fields_clear_result(self):
        for message in (b'TARGET V=1 X=33000 Y=10 Z=0 N=2 SRC=MICRO IN=1',
                        b'TARGET V=1 X=1 Y=10 Z=0 N=0 SRC=MICRO IN=1',
                        b'TARGET V=1 X=1 Y=10 Z=0 N=2 SRC=MICRO IN=2',
                        b'TARGET V=1 X=1 Y=10 Z=0 N=2 SRC=MICRO IN=1 EXTRA=9'):
            self.target_line(b'TARGET V=1 X=1 Y=10 Z=0 N=2 SRC=MICRO IN=1')
            self.assertEqual(self.target_line(message),0)
            self.assertEqual(self.target()['flags'],0)
        self.target_line(b'TARGET V=0')
        D.p1_input_epoch(self.server.state,2,self.server.now,1)
        self.assertEqual(self.target()['flags'],0)
        self.target_line(b'TARGET V=0')
        D.p1_motion_observation(self.server.state,42)
        self.assertEqual(self.server.request('STOP')[0],0)
        self.assertEqual(self.target()['flags'],0)

    def test_identity_boot_marker_verified_reply_and_source_reset(self):
        v=self.version()
        self.assertEqual((v['flags'],v['radar'],v['w803']),(0,'','W803_P2_FIELDDIAG_20261203'))
        self.assertEqual(self.record_version(0),1)
        self.assertEqual((self.version()['flags'],self.version()['calibration_origin']),(1,0))
        for origin in (1,2,3):
            self.assertEqual(self.record_version(1,origin),1)
            v=self.version()
            self.assertEqual((v['flags'],v['calibration_origin'],v['radar']),(3,origin,RADAR_ID.decode()))
        self.assertEqual(self.record_version(1,1,b'unexpected whitespace'),0)
        self.server.tick(12000)
        self.assertEqual((self.version()['flags'],self.version()['calibration_origin']),(1,0))
        D.p1_source(self.server.state,0,self.server.now)
        self.assertEqual((self.version()['flags'],self.version()['radar']),(0,''))

if __name__=='__main__':
    unittest.main()
