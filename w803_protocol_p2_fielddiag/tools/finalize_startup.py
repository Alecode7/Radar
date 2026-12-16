"""Audit and release P2/V30 for the next user-operated board test."""
from pathlib import Path
from datetime import datetime
import hashlib,json,re,shutil,subprocess,zipfile
from ide_build import ROOT,source_hashes,image_audit,sha,TOOLCHAIN

BASE=ROOT.parent/'w803_protocol_p1'
RADAR=ROOT.parent/'radar_startup_v30'
OLD_RADAR=ROOT.parent/'radar_protocol_v29'
DELIVERY=ROOT.parent/'启动自检联调_20261120'
FW='W803_PROTOCOL_P2_20261120'
RP=Path('sdk/project/mmwave/radar_analysis_sleep')

def load(p):return json.loads(Path(p).read_text(encoding='utf-8'))
def save(p,v):Path(p).write_text(json.dumps(v,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
def method(p,name):
    s=Path(p).read_text(encoding='utf-8');m=re.search(r'\b'+name+r'\s*\([^;{}]*\)\s*\{',s);assert m,name
    at=m.end();depth=1
    while depth:
        depth+=(s[at]=='{')-(s[at]=='}');at+=1
    return s[m.start():at]
def bundle(p,files,base):
    with zipfile.ZipFile(p,'w',zipfile.ZIP_DEFLATED) as z:
        for f in files:z.write(f,f.relative_to(base).as_posix())
    with zipfile.ZipFile(p) as z:
        assert z.testzip() is None
        for f in files:assert hashlib.sha256(z.read(f.relative_to(base).as_posix())).hexdigest()==sha(f)

def main():
    build=load(ROOT/'build-verification.json');assert build['firmware_id']==FW
    assert build['source_hashes']==source_hashes()
    image=Path(build['image']);assert sha(image)==build['sha256'];image_audit(image)
    assert {'uart1','uart3'}.issubset(build['linked_device_registry']['devices'])
    checks=load(ROOT/'protocol-revision-verification.json');assert checks['passed'] and checks['tests']==115
    for rel,digest in checks['evidence'].items():assert sha(ROOT/rel)==digest,rel
    gui=load(ROOT/'gui-verification.json');assert gui['passed'] and gui['gui_sha256']==sha(ROOT/'Host/protocol_gui.py') and not gui['serial_opened']
    counts={'protocol_runtime_storage_and_startup':115}
    for file,num in [('native-verification.json',19),('snapshot-verification.json',17),('release-verification.json',17)]:
        assert load(ROOT/file)['passed']==num;counts[file]=num
    math=load(ROOT/'release-verification.json');assert math['firmware']==FW
    assert sum(x['estimates'] for x in math['replays'].values())==189
    assert all(x['bit_differences_from_frozen_rotate16']==0 for x in math['replays'].values())
    for file,num in [('stream-verification.json',12),('boot-verification.json',7)]:
        assert load(RADAR/file)['passed']==num;counts['radar_'+file]=num
    frozen=[]
    for folder in ('Algorithm','Drivers'):
        for f in (BASE/folder).iterdir():
            if f.is_file():assert sha(f)==sha(ROOT/folder/f.name),f;frozen.append(str(Path(folder)/f.name))
    for rel in ('App/snapshot_heart.c','App/snapshot_heart.h','BSP/board_uart.c','BSP/board_uart.h','device_table.toml'):
        assert sha(BASE/rel)==sha(ROOT/rel),rel;frozen.append(rel)
    for rel,digest in load(BASE/'source-lock.json').items():assert sha(BASE/rel)==digest,rel
    protected=['sdk/project/mmwave/radar_analysis_sleep/app/src/sleep_detect.c',
        'sdk/project/mmwave/radar_analysis_sleep/app/inc/sleep_detect.h',
        'sdk/project/mmwave/radar_analysis_sleep/app/src/v6_heart_device.c',
        'sdk/project/mmwave/radar_analysis_sleep/app/inc/prj_config.h',
        'sdk/platform/utils/img_cfg_template.yml','sdk/subsys/mmw/mmw_algorithm/mmw_alg_ant_calibration.c',
        'sdk/subsys/mmw/mmw_algorithm/mmw_alg_ant_calibration.h']
    for rel in protected:assert sha(RADAR/rel)==sha(OLD_RADAR/rel),rel
    for rel,names in {'app/src/main.c':['human_motion_default_config'],
        '../../../subsys/mmw/mmw_cmd_sleep/src/mmw_report.c':[]}.items():
        for name in names:assert method(RADAR/RP/rel,name)==method(OLD_RADAR/RP/rel,name),name
    report_file=Path('sdk/subsys/mmw/mmw_cmd_sleep/src/mmw_report.c')
    for name in ('sleep_breath_phase_sample_get','sleep_heart_raw_sample_get'):
        assert method(RADAR/report_file,name)==method(OLD_RADAR/report_file,name),name
    shell=Path('sdk/subsys/mmw/mmw_cmd/src/mmw_shell.c')
    before=method(OLD_RADAR/shell,'cmd_mmw_start');after=method(RADAR/shell,'cmd_mmw_start')
    after=re.sub(r'    if\(!radar_boot_ready\(\)\) \{.*?return -108;\}\n','',after)
    assert before==after,'Start behavior must differ only by the explicit readiness guard'
    radar_image=RADAR/'release/RS6130_V30_STARTUP_20261120.img'
    assert radar_image.exists() and b'UART_RADAR_STARTUP_20261120_V30' in radar_image.read_bytes()
    rb=RADAR/RP/'cdk_6130_1812_xip_cpus_sleep'
    assert sha(radar_image)==sha(rb/'output/mrs6130_p1812.img')
    assert (rb/'Obj/psdf.elf').stat().st_mtime>=max(p.stat().st_mtime for p in (RADAR/'sdk').rglob('*')
        if p.is_file() and p.suffix in ('.c','.h') and not {'Obj','Lst','output','.cache'}.intersection(p.parts))
    rtool=Path('D:/C-Sky/CDKRepo/Toolchain/XTGccElfNewlib/V3.1.0/R/bin')
    symbols=subprocess.check_output([str(rtool/'riscv64-unknown-elf-nm.exe'),str(rb/'Obj/psdf.elf')],text=True)
    for symbol in ('radar_boot_ready','radar_boot_frame','cmd_mmw_pctl'):assert re.search(r'\b'+symbol+r'$',symbols,re.M),symbol
    assert not re.search(r'\bhr_core_\w+$',symbols,re.M)
    rlog=(RADAR/'build-logs/make.log').read_text(encoding='utf-8',errors='replace')
    assert not re.search(r'\b(?:warning|error):',rlog,re.I)
    wlog=Path(build['build_log']).read_text(encoding='utf-8');assert not re.search(r'\b(?:warning|error):',wlog,re.I)
    mapped=int(re.search(r'SRAM:\s+(\d+)\s+B',wlog)[1]);memory=load(RADAR/'build-logs/memory-exact.json')[0]
    release=ROOT/'release';release.mkdir(exist_ok=True);fls=release/(FW+'.fls');shutil.copy2(image,fls);image_audit(fls)
    total=sum(counts.values());assert total==187
    report=dict(date='2026-11-20',firmware_w803=FW,firmware_radar='UART_RADAR_STARTUP_20261120_V30',
        protocol='RSP 1.1 / D0.9 startup test candidate / capability revision4',software_checks=counts,software_check_total=total,
        automatic_default_on_if_no_saved_policy=True,saved_policy_preserved=True,first_frame_check=True,
        source_callback_counter_is_not_person_or_heart_evidence=True,unsupported_full_hardware_tests=['Full RAM','Full Flash','Measured supply voltage','RF performance BIST'],
        startup_fault_cases=26,policy_truncated_write_positions=32,policy_corrupted_bits=256,
        original_config_truncated_write_positions=80,original_config_corrupted_bits=640,
        recorded_iq_frames=4665,rotation_estimates=189,rotation_differences=0,heart_files_byte_identical=frozen,
        radar_protected_files_byte_identical=protected,w803_sram_mapped=mapped,radar_sram_mapped=memory['sram_mapped_bytes'],
        gui_mock_validation=True,serial_opened=False,flashed=False,calibration_written=False,board_verified=False,
        images=[dict(path=str(f),bytes=f.stat().st_size,sha256=sha(f),modified_local=datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec='seconds')) for f in (fls,radar_image)])
    save(ROOT/'verification.json',report);save(RADAR/'verification.json',report);save(ROOT/'source-lock.json',source_hashes())
    DELIVERY.mkdir(exist_ok=True)
    for folder in ('firmware','Host','MCU','verification'):(DELIVERY/folder).mkdir(exist_ok=True)
    for f in (fls,radar_image):shutil.copy2(f,DELIVERY/'firmware'/f.name)
    for source,target in [(ROOT/'Host',DELIVERY/'Host'),(ROOT/'protocol/reference',DELIVERY/'MCU')]:
        for f in source.iterdir():
            if f.is_file():shutil.copy2(f,target/f.name)
    for f in (ROOT/'protocol').iterdir():
        if f.is_file() and f.suffix in ('.md','.json'):shutil.copy2(f,DELIVERY/f.name)
    for f in ROOT.glob('*verification.json'):shutil.copy2(f,DELIVERY/'verification'/f.name)
    for name in ('stream-verification.json','boot-verification.json'):shutil.copy2(RADAR/name,DELIVERY/'verification'/('radar-'+name))
    shutil.copy2(ROOT/'verification.json',DELIVERY/'verification.json')
    excluded={'build','native-output','build-logs','release','logs','__pycache__'}
    sources=[p for p in ROOT.rglob('*') if p.is_file() and not excluded.intersection(p.relative_to(ROOT).parts) and p.suffix!='.log' and p.name!='release-manifest.json']
    sourcezip=release/(FW+'_source.zip');bundle(sourcezip,sources,ROOT)
    manifest=dict(created_local=datetime.now().isoformat(timespec='seconds'),software_checks=187,board_acceptance_pending=True,
        source_hashes_w803={p.relative_to(ROOT).as_posix():sha(p) for p in sources},
        source_hashes_radar={p.relative_to(RADAR).as_posix():sha(p) for p in (RADAR/'sdk').rglob('*') if p.is_file() and
                            not {'Obj','Lst','output','.cache','__pycache__'}.intersection(p.relative_to(RADAR).parts) and p.suffix not in ('.img','.bin')},
        artifacts=report['images']+[dict(path=str(sourcezip),sha256=sha(sourcezip),bytes=sourcezip.stat().st_size)],
        serial_opened=False,flashed=False,calibration_written=False)
    save(ROOT/'release-manifest.json',manifest);save(RADAR/'release-manifest.json',manifest);save(DELIVERY/'release-manifest.json',manifest)
    (DELIVERY/'FIRMWARE_SHA256SUMS.txt').write_text(''.join(f'{sha(f)}  firmware/{f.name}\n' for f in (fls,radar_image)),encoding='utf-8')
    archive=DELIVERY/'MRS6130_启动自检联调_P2_V30_20261120.zip'
    inputs=[p for p in DELIVERY.rglob('*') if p.is_file() and p.suffix!='.zip' and p.name!='SHA256SUMS.txt']
    bundle(archive,inputs,DELIVERY)
    (DELIVERY/'SHA256SUMS.txt').write_text(f'{sha(archive)}  {archive.name}\n',encoding='utf-8')
    print(json.dumps(dict(images=report['images'],software_checks=187,w803_sram=mapped,radar_sram=memory['sram_mapped_bytes'],
                         archive=str(archive),archive_sha256=sha(archive),board_verified=False),ensure_ascii=False,indent=2))

if __name__=='__main__':main()
