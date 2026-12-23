# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = [('data', 'data')]
binaries = []
hiddenimports = []
tmp_ret = collect_all('rapidocr_onnxruntime')
datas += tmp_ret[0]
binaries += tmp_ret[1]
hiddenimports += tmp_ret[2]

# Strip unused angle-classifier ONNX model (RapidOCR runs with use_angle_cls=False)
datas = [
    item for item in datas
    if 'ch_ppocr_mobile_v2.0_cls_infer.onnx' not in str(item[0]).replace('\\', '/').lower()
]

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'unittest',
        'pydoc',
        'doctest',
        'asyncio',
        'sqlite3',
        'xmlrpc',
        'PIL._avif',
    ],
    noarchive=False,
    optimize=0,
)

# Strip unused 39.3 MB OpenCV FFmpeg video codec DLL & AVIF codec (P2-05)
_DROP_BINARY_TOKENS = (
    'opencv_videoio_ffmpeg',
    'pil\\_avif',
    'pil/_avif',
    '_avif.',
)
a.binaries = [
    b for b in a.binaries
    if not any(tok in str(b[0]).lower() or tok in str(b[1]).lower() for tok in _DROP_BINARY_TOKENS)
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='WoWChatTranslate',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
