"""Synthetic mixed streams through actual C and independent Python parsers."""
from pathlib import Path
import ctypes as C
import json
import struct
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))
from test_protocol import D, Callback
from rsp_protocol import Parser, IDS, crc, encode


def main():
    vectors=json.loads((ROOT/'protocol/golden_vectors.json').read_text(encoding='utf-8'))
    good=[bytes.fromhex(v['frame']) for v in vectors['unsolicited_vectors']]
    good.insert(1,bytes.fromhex(vectors['request_response_vectors'][0]['response']))
    invalid=bytearray(encode(1,IDS['IDENTITY'],123));invalid[4]=3
    struct.pack_into('<H',invalid,len(invalid)-2,crc(invalid[2:-2]))
    bad_crc=bytes.fromhex(vectors['invalid_crc']['request'])
    stream=b'noise\x00\xff'+bytes(invalid)+bad_crc+b''.join(good)
    seen=[]
    @Callback
    def got(data,n,_):seen.append(C.string_at(data,n))
    state=C.create_string_buffer(300)
    for split in range(len(stream)+1):
        seen.clear();D.p1_parser_init(state)
        D.p1_parser_feed(state,stream[:split],split,0,got,None)
        D.p1_parser_feed(state,stream[split:],len(stream)-split,1,got,None)
        assert seen==good,('C',split)
        p=Parser();decoded=p.feed(stream[:split],0)+p.feed(stream[split:],1)
        actual=[encode(f.kind,f.id,f.sequence,f.body) for f in decoded]
        assert actual==good,('Python',split)
    valid=encode(1,IDS['IDENTITY'],124)
    prefix=encode(1,IDS['OPEN'],125,bytes(16))[:14]+valid
    seen.clear();D.p1_parser_init(state)
    D.p1_parser_feed(state,prefix,len(prefix),0,got,None)
    assert not seen
    D.p1_parser_poll(state,201,got,None);assert seen==[valid]
    p=Parser();assert not p.feed(prefix,0)
    assert [encode(f.kind,f.id,f.sequence,f.body) for f in p.feed(b'',201)]==[valid]
    report=dict(synthetic=True,passed=True,serial_opened=False,streams=[
        dict(name='noise_reserved_kind_bad_crc_and_interleaved_response_result_event_heartbeat',
             hex=stream.hex(),expected=[f.hex() for f in good],all_split_positions=len(stream)+1),
        dict(name='expired_partial_frame_with_valid_frame_behind',hex=prefix.hex(),poll_at_ms=201,expected=[valid.hex()])])
    (ROOT/'protocol/golden_streams.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print('Golden streams: 2 passed in C/Python; mixed stream split positions:',len(stream)+1)


if __name__=='__main__':main()
