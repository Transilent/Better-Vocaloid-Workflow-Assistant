"""Local dependency diagnostics; no installation or global configuration."""
if __package__ in (None, ""):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse
import datetime as dt
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from stat import S_ISREG

from vwa import APP_ROOT, COMPONENTS_ROOT, DATA_ROOT
from vwa.app.vwa_paths import dependency_manifest, relative_file_stat, resolve_component_path, resolved_root
from vwa.app.common import ROOT, TOOL_PATHS, atomic_json, file_hash, load_config
from vwa.preparation.preparation_languages import QWEN_TITLE

QWEN_MISSING_GUIDANCE = ('中文、粤语和英文歌词识别需要 Qwen3-ASR。请打开“模型与组件 → 中文 / 粤语 / 英文歌词识别”下载或修复；'
                         '下载可取消并继续。')


def check(full=False, features=None, *, tool_paths=None, core_only=False):
    started = time.monotonic()
    config = load_config()
    missing = []
    selected = {'core'} if (core_only and features is None) else (set(features) if features is not None else None)
    paths = tool_paths if tool_paths is not None else (TOOL_PATHS if selected is None else ('python', 'ffmpeg'))
    for key in paths:
        value = config.get(key)
        if not value or not Path(value).exists():
            missing.append({"component": key, "file": value or "未配置"})
    manifest_root = None if ROOT == APP_ROOT else ROOT
    if full:
        manifest = dependency_manifest() if manifest_root is None else dependency_manifest(manifest_root)
        files = manifest["entries"]
    else:
        from vwa.app.dependency_profiles import manifest_index
        _, _, files = manifest_index(dependency_manifest, manifest_root)
    from vwa.ui.quick_runtime import legacy_widget_runtime_file
    files = [e for e in files if not legacy_widget_runtime_file(e['file'])]
    if selected is not None:
        from vwa.app.dependency_profiles import group
        files = [e for e in files if group(e['file']) in selected]
    root, verified_dirs = resolved_root(ROOT), set()
    split_components = (ROOT == APP_ROOT and COMPONENTS_ROOT != ROOT)
    comp_root, comp_verified_dirs = (resolved_root(COMPONENTS_ROOT), set()) if split_components else (None, None)

    def verify(entry):
        try:
            path, info = None, None
            if comp_root is not None:
                c_path, c_info = relative_file_stat(comp_root, entry["file"], comp_verified_dirs)
                if c_info is not None:
                    path, info = c_path, c_info
            if info is None:
                path, info = relative_file_stat(root, entry["file"], verified_dirs)
            if info is None or not S_ISREG(info.st_mode) or info.st_size != entry["bytes"]:
                return {"component": "dependency_file", "file": entry["file"], "reason": "文件缺失或大小不符"}
            elif full and file_hash(path) != entry["sha256"]:
                return {"component": "dependency_file", "file": entry["file"], "reason": "SHA-256 不符"}
        except OSError:
            return {"component": "dependency_file", "file": entry["file"], "reason": "校验时无法读取文件"}
        return None

    checked = 0
    pool = ThreadPoolExecutor(max_workers=4 if full else 1)
    completed_cleanly = False
    try:
        for issue in pool.map(verify, files):
            if issue:
                missing.append(issue)
            checked += 1
            if full and checked % 4000 == 0:
                print(f"已校验 {checked}/{len(files)} 个依赖文件。", flush=True)
        completed_cleanly = True
    finally:
        pool.shutdown(wait=completed_cleanly, cancel_futures=not completed_cleanly)
    native_audio = {}
    native_dir = resolve_component_path('components/native-audio') if ROOT == APP_ROOT else ROOT / 'components/native-audio'
    for dll in ('vwa_chorus_pitch.dll', 'vwa_native_output.dll', 'vwa_mixdown_core.dll'):
        present = (native_dir / dll).is_file()
        native_audio[dll] = present
        if selected is None and native_dir.is_dir() and not present:
            missing.append({'component': 'native_audio', 'file': f'components/native-audio/{dll}',
                            'reason': '原生音频库缺失（可能被安全软件误删）'})
    qt6_ready = (ROOT / 'runtime/qt6/PySide6/plugins/platforms/qwindows.dll').is_file()
    if selected is None and (ROOT / 'runtime/qt6').is_dir() and not qt6_ready:
        missing.append({'component': 'qt6_runtime', 'file': 'runtime/qt6/PySide6/plugins/platforms/qwindows.dll',
                        'reason': 'Qt Quick 运行库插件缺失'})
    return {"state": "failed" if missing else "passed", "mode": "sha256" if full else "startup",
            "checked_files": checked, "errors": missing,
            "feature_states": feature_states(selected, missing),
            "native_audio": native_audio, "qt6_ready": qt6_ready,
            "seconds": round(time.monotonic() - started, 2),
            "updated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds")}


def feature_states(features, errors):
    """Keep Chinese and Japanese checks independent for task startup gating."""
    from vwa.app.dependency_profiles import LABELS, group
    selected = set(LABELS) if features is None else set(features)
    states = {name: {'state': 'ready', 'missing': []} for name in selected}
    for error in errors:
        name = error.get('file')
        feature = group(name) if isinstance(name, str) and error.get('component') == 'dependency_file' else 'core'
        if feature not in states:
            continue
        states[feature]['missing'].append(name or error.get('reason', '运行库'))
        states[feature]['state'] = 'missing'
    return states


def missing_guidance(errors):
    """Build feature-specific recovery text without blaming unrelated models."""
    from vwa.app.dependency_profiles import group, LABELS
    labels = set()
    for error in errors:
        if error.get('component') != 'dependency_file':
            continue
        name = error.get('file')
        if isinstance(name, str):
            labels.add(LABELS[group(name)])
    parts = []
    if QWEN_TITLE in labels:
        parts.append(QWEN_MISSING_GUIDANCE)
    if '日语歌词识别' in labels:
        parts.append('日语模型缺失（日语歌词识别 · Romaji ASR）。请恢复“日语歌词识别”对应的模型文件。')
    other = sorted(labels - {QWEN_TITLE, '日语歌词识别'})
    if other:
        prefix = '同时缺少：' if parts else '缺少：'
        parts.append(prefix + '、'.join(other) + '。请前往「模型与组件」一键安装或修复缺失组件。')
    if not parts and errors and all(error.get('component') != 'dependency_file' for error in errors):
        parts.append('缺少所需组件，请打开模型与组件页检查并补装。')
    return ' '.join(parts) or '所需运行库或模型缺失。'


def validate(features=None):
    result = check(features={'core'} if features is None else features)
    if result["errors"]:
        details = "\n".join(str(e.get("file") or e.get("reason") or e) for e in result["errors"][:10])
        raise FileNotFoundError(missing_guidance(result["errors"]) + "\n" + details)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="检查 Vocaloid Workflow Assistant 目录中的运行库与模型")
    parser.add_argument("--full", action="store_true", help="逐文件 SHA-256 校验")
    args = parser.parse_args()
    try:
        result = check(args.full)
    except Exception as exc:
        result = {"state": "failed", "errors": [{"reason": str(exc)}]}
    atomic_json(DATA_ROOT / "依赖检查报告.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["state"] == "passed" else 1)
