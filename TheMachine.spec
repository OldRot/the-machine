# -*- mode: python ; coding: utf-8 -*-

datas = [('frontend', 'frontend'), ('personality.seed.json', '.'), ('docs/turkce-sozluk.md', 'docs')]
binaries = []
hiddenimports = ['win32serviceutil', 'servicemanager', 'win32service', 'win32event']

# Ana Python ortamındaki ML/medya yığını uygulamaya dahil değil; PyInstaller'ın
# zincirleme toplamasını engelle (exe boyutu esas buradan şişiyordu).
excludes = [
    'torch', 'torchaudio', 'torchvision', 'transformers', 'matplotlib',
    'pandas', 'scipy', 'numba', 'llvmlite', 'paddle', 'yt_dlp', 'librosa',
    'soundfile', 'av', 'cv2', 'tensorflow', 'IPython', 'jedi', 'parso',
    'sklearn', 'sympy', 'onnxruntime', 'mediapipe', 'notebook', 'pytest',
]


a = Analysis(
    ['machine_app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='TheMachine',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='TheMachine',
)
