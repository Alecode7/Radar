"""Package the reviewed P1.1 without overwriting P1/V29 baseline releases."""
from datetime import datetime
from pathlib import Path
import json
import re
import shutil
import zipfile

from ide_build import ROOT, source_hashes, image_audit, sha

RADAR=ROOT.parent/'radar_protocol_v29'
BASE=ROOT.parent/'w803_live_heart_r1'
DELIVERY=ROOT.parent/'协议交付_20261120_P1.1'
FIRMWARE='W803_PROTOCOL_P1_1_20261120'


def load(path):return json.loads(Path(path).read_text(encoding='utf-8'))
def save(path,data):Path(path).write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


def archive(path,files,base):
    with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as z:
        for p in sorted(files):z.write(p,p.relative_to(base).as_posix())
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        for p in files:
            import hashlib
            assert hashlib.sha256(z.read(p.relative_to(base).as_posix())).hexdigest()==sha(p)


def main():
    build=load(ROOT/'build-verification.json');assert build['firmware_id']==FIRMWARE
    assert build['source_hashes']==source_hashes(),'Build after saving source changes'
    image=Path(build['image']);assert sha(image)==build['sha256'];image_audit(image)
    assert {'uart1','uart3'}.issubset(build['linked_device_registry']['devices'])
    report=load(ROOT/'protocol-revision-verification.json');assert report['passed'] and report['tests']==89
    for rel,digest in report['evidence'].items():assert sha(ROOT/rel)==digest,rel
    for folder in ('Algorithm','Drivers'):
        for p in (BASE/folder).iterdir():
            if p.is_file():assert sha(p)==sha(ROOT/folder/p.name),p
    for rel in ('App/snapshot_heart.c','App/snapshot_heart.h','BSP/board_uart.c','BSP/board_uart.h','device_table.toml'):
        assert sha(BASE/rel)==sha(ROOT/rel),rel
    counts={'protocol_and_review':89}
    for name,number in [('native-verification.json',19),('snapshot-verification.json',17),('release-verification.json',17)]:
        assert load(ROOT/name)['passed']==number;counts[name]=number
    math=load(ROOT/'release-verification.json');assert math['firmware']==FIRMWARE
    assert sum(v['estimates'] for v in math['replays'].values())==189
    assert all(v['bit_differences_from_frozen_rotate16']==0 for v in math['replays'].values())
    radar_image=RADAR/'release/RS6130_V29_PROTOCOL_20261120.img'
    assert sha(radar_image)=='04f6df13dc4a41ae1f4867368aa47cb762808a62784c7324c1cecce0e5ca20db'
    # V29 source and calibration are unchanged from its original release.
    radar_manifest=load(RADAR/'release-manifest.json')
    for rel,digest in radar_manifest['software_sources_radar'].items():assert sha(RADAR/rel)==digest,rel
    assert load(RADAR/'stream-verification.json')['passed']==12;counts['radar_stream']=12
    gui=load(ROOT/'gui-verification.json');assert gui['widgets_created'] and not gui['serial_opened']
    assert gui['gui_sha256']==sha(ROOT/'Host/protocol_gui.py') and gui['range_unavailable_not_shown_as_normal']
    vectors=load(ROOT/'protocol/golden_vectors.json');streams=load(ROOT/'protocol/golden_streams.json')
    assert len(vectors['request_response_vectors'])==29 and len(vectors['unsolicited_vectors'])==4 and streams['passed']
    old_image=ROOT/'release/W803_PROTOCOL_P1_20261120.fls'
    assert sha(old_image)=='b4d93032dd74b2c6f8ae8624ae9e972f7d72da2896289ba6c443c2f6f55fbca9'
    fls=ROOT/'release'/f'{FIRMWARE}.fls';shutil.copy2(image,fls);image_audit(fls)
    log=Path(build['build_log']).read_text(encoding='utf-8')
    memory=int(re.search(r'SRAM:\s+(\d+)\s+B',log)[1])
    verification=dict(date='2026-11-20',firmware_w803=FIRMWARE,firmware_radar='UART_RADAR_PROTOCOL_20261120_V29',
        protocol='RSP 1.1 / D0.8 capability structure revision3',software_delivery_complete=True,
        checks=counts,software_check_total=sum(counts.values()),golden_pairs=29,golden_push_types=4,golden_streams=2,
        recorded_iq_frames=4665,rotation_estimates=189,rotation_differences_from_frozen=0,
        heart_core_files_unchanged=True,snapshot_files_unchanged=True,radar_v29_files_unchanged=True,
        previous_p1_image_preserved=True,w803_sram_mapped_bytes=memory,w803_sram_region_bytes=163840,
        serial_opened=False,flashed=False,board_validated=False,accuracy_verified=False,
        pending_board_checks=['UART and controller integration','P1.1/V29 alarm recovery and stopped statistics',
            'NVS power cycle and power-cut','Independent resets and boot identities','Concurrent heart/protocol latency and long runtime'],
        images=[dict(path=str(p),bytes=p.stat().st_size,sha256=sha(p)) for p in (fls,radar_image)])
    assert verification['software_check_total']==154
    save(ROOT/'verification.json',verification);save(ROOT/'source-lock.json',source_hashes())
    excluded={'build','build-logs','native-output','release','logs','__pycache__'}
    files=[p for p in ROOT.rglob('*') if p.is_file() and not excluded.intersection(p.relative_to(ROOT).parts)
           and p.suffix not in ('.log','.zip') and p.name!='release-manifest.json']
    source_zip=ROOT/'release'/f'{FIRMWARE}_source.zip';archive(source_zip,files,ROOT)
    for folder in ('firmware','Host','MCU','verification'):(DELIVERY/folder).mkdir(parents=True,exist_ok=True)
    for p in (fls,radar_image):shutil.copy2(p,DELIVERY/'firmware'/p.name)
    for p in (ROOT/'Host').iterdir():
        if p.is_file():shutil.copy2(p,DELIVERY/'Host'/p.name)
    for p in (ROOT/'protocol/reference').iterdir():
        if p.is_file():shutil.copy2(p,DELIVERY/'MCU'/p.name)
    for p in (ROOT/'protocol').iterdir():
        if p.is_file() and p.suffix in ('.md','.json'):shutil.copy2(p,DELIVERY/p.name)
    for p in ROOT.glob('*verification.json'):shutil.copy2(p,DELIVERY/'verification'/p.name)
    shutil.copy2(ROOT/'verification.json',DELIVERY/'verification.json')
    (DELIVERY/'README.md').write_text('''# P1.1＋V29 协议交付

2026-11-20。D0.8保留RSP 1.1封装，完善状态和异常处理。154项软件检查通过，另验证两组混合报文流；尚未烧录或实板验收。

- W803固件：`firmware/W803_PROTOCOL_P1_1_20261120.fls`。
- 雷达固件：`firmware/RS6130_V29_PROTOCOL_20261120.img`，与初版V29相同。
- 协议：根目录`协议D0.8_状态语义与异常处理.md`；D0.7保留作历史。
- 主板接入：`MCU/mcu_rsp.h/.c`及README。
- 图形工具：安装`Host/requirements.txt`后运行`python -B Host/protocol_gui.py`，点击连接才打开串口。
- 报告：`verification.json`及`verification/`；固件校验见`FIRMWARE_SHA256SUMS.txt`。

已在使用V29的设备本轮只需更新W803；仍是V28或更早雷达固件时，首次接入P1/P1.1必须两侧配套升级。

产品串口为六针无数字TX/RX，模块TX=PB6/J1.2、RX=PB7/J1.5，115200 8N1、3.3V逻辑，TX/RX交叉、GND共地。02口保留W803烧录/日志；运行时01口不并接电脑TX。烧录和白F/黄G/PA0/Y3时序沿用项目已确认方法。

修复：通信恢复不清除既有告警；逻辑STOP冻结统计；Python严格拒绝2400ms及以后才完成处理的回复。新增量程不可评估提示、完整身份8102推送、诊断查询和状态变化上报，旧8101长度保留。心率仍为double ROTATE16，每16频点重锚。

连接后先确认控制/安装读回，再显式开始监护。检查同床通信间断后的告警保留和新证据恢复、STOP后至少一分钟统计不变、量程外阈值不可评估、独立重启和旧身份推送隔离。真实Flash断电、长测及通信并行计算性能仍待实板验证。无可靠估计不等于呼吸暂停，软件检查不代表人体测量准确性。
''',encoding='utf-8',newline='\n')
    manifest=dict(created_local=datetime.now().isoformat(timespec='seconds'),stage='SOFTWARE_COMPLETE_BOARD_ACCEPTANCE_PENDING',
                  firmware=FIRMWARE,protocol=verification['protocol'],software_checks=154,
                  software_sources_w803={p.relative_to(ROOT).as_posix():sha(p) for p in files},
                  artifacts=[dict(path=str(p),bytes=p.stat().st_size,sha256=sha(p)) for p in (fls,radar_image,source_zip)],
                  serial_opened=False,flashed=False,calibration_written=False,board_verified=False)
    save(ROOT/'release-manifest.json',manifest);save(DELIVERY/'release-manifest.json',manifest)
    (DELIVERY/'FIRMWARE_SHA256SUMS.txt').write_text(''.join(f'{sha(p)}  firmware/{p.name}\n' for p in (fls,radar_image)),encoding='ascii')
    package=DELIVERY/'MRS6130_协议交付_P1.1_V29_20261120.zip'
    package_files=[p for p in DELIVERY.rglob('*') if p.is_file() and p.suffix!='.zip' and p.name!='SHA256SUMS.txt']
    archive(package,package_files,DELIVERY)
    (DELIVERY/'SHA256SUMS.txt').write_text(''.join(f'{sha(p)}  {p.name}\n' for p in (fls,radar_image,source_zip,package)),encoding='utf-8')
    print(json.dumps(dict(software_checks=154,firmware=str(fls),sha256=sha(fls),bytes=fls.stat().st_size,
                         package=str(package),package_sha256=sha(package),sram=memory,board_validated=False),ensure_ascii=False,indent=2))


if __name__=='__main__':main()
