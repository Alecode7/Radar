"""Recipient client edge cases; no physical UART or configuration writes."""
import struct
import unittest
from test_python_client import MemoryPort
from test_mcu_client import Pair,D,C
from rsp_protocol import SerialClient,IDS,encode,decode,ConnectionChanged

class DeliveryClientTests(unittest.TestCase):
    def test_all_frames_in_read_are_delivered_even_after_response(self):
        port=MemoryPort();client=SerialClient(port);client.open_link();seen=[]
        original=port.write
        def write(data):
            n=original(data)
            port.rx.extend(encode(4,IDS['BOOT_PUSH'],77,bytes(96)))
            return n
        port.write=write;client.on_frame=seen.append
        client.exchange(IDS['CONTROL'])
        self.assertEqual([(f.kind,f.id) for f in seen],[(2,IDS['CONTROL']),(4,IDS['BOOT_PUSH'])])

    def test_reboot_in_same_read_after_reply_cannot_leave_old_session_valid(self):
        port=MemoryPort();client=SerialClient(port);client.open_link()
        original=port.write
        def write(data):
            n=original(data)
            port.rx.extend(encode(4,IDS['HEARTBEAT'],78,struct.pack('<QQQII4B',0x9999111122223333,0,0,0,0,0,0,0,0)))
            return n
        port.write=write
        with self.assertRaises(ConnectionChanged):client.exchange(IDS['CONTROL'])
        self.assertEqual(client.token,0)

    def test_normal_io_does_not_reapply_identical_timeout(self):
        class Port(MemoryPort):
            def __init__(self):
                super().__init__();self.settings=0;self._timeout=.05;self._write_timeout=.5
            @property
            def timeout(self):return self._timeout
            @timeout.setter
            def timeout(self,value):self.settings+=1;self._timeout=value
            @property
            def write_timeout(self):return self._write_timeout
            @write_timeout.setter
            def write_timeout(self,value):self.settings+=1;self._write_timeout=value
        port=Port();client=SerialClient(port);client.open_link()
        client.exchange(IDS['CONTROL'])
        self.assertEqual(port.settings,0)

    def test_mcu_can_query_boot_status_without_token_payload(self):
        pair=Pair();pair.open();request=pair.begin('BOOT_STATUS')
        self.assertTrue(request)
        frame=decode(request);self.assertEqual(frame.body,b'')
        # Generic service fixture does not enable startup: successful 96-byte
        # decode here is checked using an independently encoded wire reply.
        body=struct.pack('<HH',0,0)+bytes(96)
        pair.feed(encode(2,IDS['BOOT_STATUS'],frame.sequence,body))
        id=C.c_uint16();error=C.c_uint16();out=C.create_string_buffer(256)
        n=D.mcu_rsp_reply(pair.client,C.byref(id),C.byref(error),out,256)
        self.assertEqual((n,id.value,error.value),(96,IDS['BOOT_STATUS'],0))
        self.assertEqual(out.raw[:n],bytes(96))

    def test_mcu_rejects_arbitrary_unscoped_ids(self):
        pair=Pair();pair.open()
        self.assertEqual(pair.begin('IDENTITY'),b'')
        self.assertEqual(pair.begin('BOOT_STATUS',b'x'),b'')

if __name__=='__main__':unittest.main()
