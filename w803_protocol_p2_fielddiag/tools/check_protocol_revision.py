"""Run protocol regressions and record evidence for this exact source/DLL set."""
from pathlib import Path
import hashlib
import importlib
import json
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))
MODULES={
    'test_protocol':'protocol-verification.json',
    'test_mcu_client':'mcu-client-verification.json',
    'test_storage':'storage-verification.json',
    'test_runtime':'runtime-verification.json',
    'test_python_client':'python-client-verification.json',
    'test_review_regressions':'review-regressions-verification.json',
    'test_semantics_v3':'semantics-verification.json',
    'test_startup':'startup-verification.json',
}


def main():
    groups={}
    for module,filename in MODULES.items():
        suite=unittest.defaultTestLoader.loadTestsFromModule(importlib.import_module(module))
        result=unittest.TextTestRunner(verbosity=1).run(suite)
        report=dict(tests=result.testsRun,passed=result.wasSuccessful(),failures=len(result.failures),errors=len(result.errors),
                    scope='Production C service/runtime with memory UART/clock/Flash/RTOS; no hardware access.',serial_opened=False)
        if module=='test_protocol':report['native_dll_sha256']=hashlib.sha256((ROOT/'native-output/protocol.dll').read_bytes()).hexdigest()
        (ROOT/filename).write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        groups[module]=report
    passed=all(group['passed'] for group in groups.values())
    files=[ROOT/'native-output'/name for name in ('protocol.dll','runtime.dll')]
    files += [ROOT/name for name in ('App/product_protocol.c','App/product_protocol.h','App/product_runtime.c','App/product_startup.c','App/product_startup.h','BSP/product_board.c','Host/rsp_protocol.py','Host/protocol_gui.py','protocol/reference/mcu_rsp.c')]
    summary=dict(passed=passed,tests=sum(g['tests'] for g in groups.values()),groups=groups,
                 evidence={p.relative_to(ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
                 serial_opened=False,flashed=False)
    (ROOT/'protocol-revision-verification.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print('Protocol revision:',summary['tests'],'tests, passed=',passed)
    return 0 if passed else 1


if __name__=='__main__':sys.exit(main())
