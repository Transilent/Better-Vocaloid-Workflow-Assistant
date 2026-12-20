"""Thin JSON CLI for fine-grained VWA chorus vocal tuning (Agent / GPT-6.3-Astra friendly)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# Automatically point VWA_COMPONENTS_DIR to sibling preview/vwa if RMVPE isn't in dev tree.
if not os.environ.get('VWA_COMPONENTS_DIR'):
    local_rmvpe = ROOT / 'dependencies/vocal2midi/experiments/RMVPE/rmvpe.onnx'
    if not local_rmvpe.is_file():
        for candidate in (ROOT.parent / 'preview/vwa', ROOT.parent / 'workspace/preview/vwa'):
            if (candidate / 'dependencies/vocal2midi/experiments/RMVPE/rmvpe.onnx').is_file():
                os.environ['VWA_COMPONENTS_DIR'] = str(candidate)
                break


def _parse_args_payload(raw_json: str | None, args_file: str | None) -> dict:
    if args_file:
        text = Path(args_file).read_text(encoding='utf-8-sig')
    elif raw_json:
        text = raw_json
    else:
        return {}
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError('参数 JSON 必须是对象。')
    return data


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='VWA Chorus Agent CLI (JSON in/out)')
    parser.add_argument('project', help='Path to .vwachorus project file')
    parser.add_argument('action', help='Operation name (init, status, add_track, import_score, '
                                         'inspect_window, report_accuracy, auto_tune_region, transpose_region, '
                                         'set_lane_binding, split_note, merge_notes, shift_notes, set_note_target, '
                                         'snap_notes, reset_notes, lock_original, set_pitch_curve, set_timing_edit, '
                                         'set_gain_curve, clear_region, level_phrases, render_clip, export_stems, '
                                         'undo, batch, describe_capabilities for precision editing and audition options)')
    parser.add_argument('--args', dest='args_json', help='JSON object string of operation arguments')
    parser.add_argument('--args-file', help='Path to JSON file containing operation arguments')
    parser.add_argument('--batch-jsonl', help='Path to JSONL file (one {"action":...} per line) for batch action')
    parser.add_argument('--pretty', action='store_true', help='Pretty-print JSON output')
    ns = parser.parse_args(argv)

    from vwa.chorus.chorus_agent_ops import dispatch_op

    # Keep stdout clean JSON by redirecting library print() calls to stderr.
    json_out = sys.stdout
    sys.stdout = sys.stderr

    def emit(obj: dict) -> None:
        text = json.dumps(obj, ensure_ascii=False, indent=2 if ns.pretty else None, allow_nan=False) + '\n'
        buf = getattr(json_out, 'buffer', None)
        if buf is not None:
            buf.write(text.encode('utf-8'))
            buf.flush()
        else:
            json_out.write(text)
            json_out.flush()

    try:
        payload = _parse_args_payload(ns.args_json, ns.args_file)
        if ns.batch_jsonl:
            if ns.action != 'batch':
                raise ValueError('--batch-jsonl 仅支持 batch 操作。')
            lines = [ln.strip() for ln in Path(ns.batch_jsonl).read_text(encoding='utf-8-sig').splitlines() if ln.strip()]
            payload['ops'] = [json.loads(ln) for ln in lines]
        result = dispatch_op(ns.project, ns.action, payload)
        emit({'ok': True, 'data': result})
        return 0
    except Exception as exc:
        emit({'ok': False, 'error': type(exc).__name__, 'message': str(exc)})
        return 1
    finally:
        sys.stdout = json_out


if __name__ == '__main__':
    raise SystemExit(main())
