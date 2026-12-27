"""Compile VWA Qt 6 Quick GLSL 440 shaders into .qsb archives.

Usage:
    python tools/compile_shaders.py            # compile all tools/shaders/*.frag
    python tools/compile_shaders.py --check    # verify outputs exist and compile cleanly
    python tools/compile_shaders.py --qsb PATH # specify qsb.exe explicitly
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SHADER_SRC_DIR = ROOT / 'tools' / 'shaders'
SHADER_OUT_DIR = ROOT / 'src' / 'quick_ui' / 'core'

# Match Qt 6 Quick multi-backend targets (SPIR-V + OpenGL ES/Core + D3D11 + Metal).
QSB_TARGETS = ('--glsl', '100es,120,150', '--hlsl', '50', '--msl', '12')


def find_qsb(explicit: str = '') -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_qsb = os.environ.get('VWA_QSB', '').strip()
    if env_qsb:
        candidates.append(Path(env_qsb))
    which_qsb = shutil.which('qsb')
    if which_qsb:
        candidates.append(Path(which_qsb))

    # Local VWA maintenance root locations.
    vwa_root = ROOT.parent.parent if ROOT.parent.name == 'workspace' else ROOT.parent
    candidates.extend([
        vwa_root / 'work' / 'qsb-tool' / 'bin' / 'qsb.exe',
        vwa_root / 'workspace' / 'tools' / 'qt6-tools' / 'PySide6' / 'qsb.exe',
        vwa_root / 'workspace' / 'tools' / 'qt6-tools' / 'qsb.exe',
    ])

    for path in candidates:
        if path.is_file():
            return path
    searched = '\n  - '.join(str(p) for p in candidates)
    raise FileNotFoundError(f'Qt 6 qsb compiler not found. Searched:\n  - {searched}')


def compile_one(qsb: Path, src: Path, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(qsb), *QSB_TARGETS, '-o', str(out), str(src)]
    result = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()
        raise RuntimeError(f'qsb failed for {src.name} (rc={result.returncode}):\n{detail}')
    # Verify reflection metadata parses cleanly.
    dump = subprocess.run(
        [str(qsb), '-d', str(out)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
    )
    if dump.returncode != 0 or 'Has 6 shaders:' not in dump.stdout:
        raise RuntimeError(f'qsb reflection check failed for {out.name}:\n{dump.stdout}\n{dump.stderr}')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Compile VWA Qt 6 Quick GLSL shaders to .qsb')
    parser.add_argument('--qsb', default='', help='Explicit path to Qt 6 qsb executable')
    parser.add_argument('--check', action='store_true', help='Verify compiled .qsb outputs exist and match fresh build')
    args = parser.parse_args(argv)

    sources = sorted(SHADER_SRC_DIR.glob('*.frag'))
    if not sources:
        print(f'No .frag shaders found in {SHADER_SRC_DIR}', file=sys.stderr)
        return 1

    qsb = find_qsb(args.qsb)
    if args.check:
        import tempfile
        with tempfile.TemporaryDirectory(prefix='vwa-qsb-check-', ignore_cleanup_errors=True) as tmp:
            for src in sources:
                expected = SHADER_OUT_DIR / f'{src.name}.qsb'
                if not expected.is_file():
                    print(f'MISSING: {expected.relative_to(ROOT)}', file=sys.stderr)
                    return 1
                probe = Path(tmp) / f'{src.name}.qsb'
                compile_one(qsb, src, probe)
                if probe.read_bytes() != expected.read_bytes():
                    print(f'OUTDATED: {expected.relative_to(ROOT)} (re-run tools/compile_shaders.py)', file=sys.stderr)
                    return 1
        print(f'OK: {len(sources)} shader(s) verified up-to-date via {qsb}')
        return 0

    for src in sources:
        out = SHADER_OUT_DIR / f'{src.name}.qsb'
        compile_one(qsb, src, out)
        print(f'COMPILED: {src.relative_to(ROOT)} -> {out.relative_to(ROOT)} ({out.stat().st_size} bytes)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
