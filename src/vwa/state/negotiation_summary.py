"""Read preparation and tuning receipts without assuming one export format."""
from pathlib import Path
from vwa.app.i18n import tr
from vwa.state.task_store import read_json

FEATURES = dict(loudness='响度', tension='张力', breathiness='气声', voicing='发声强度',
                mouthOpening='口型开度', falsetto='假声', phoneme_timing='音素时长',
                auto_breath='自动换气', vocal_modes='声线模式', pitch='音高')
REASONS = dict(requires_sv2='需要 Synthesizer V 2', no_declared_vocal_modes='声库未提供声线模式',
               falsetto_synergy='用张力和气声模拟假声', onset_velocity='用起音力度模拟时长',
               voice_color_writer_unavailable='暂不能写入音色', requires_standard_vpr='需要标准 VPR 工程')
MODES = dict(editable='稀疏可拖控点', dense='兼容密点', original='保留原曲线')


def negotiation_summary(report=None, *, capability_negotiation=None, expression_proposal=None, tuning_receipt=None):
    buckets = {key: [] for key in ('direct', 'approximated', 'unsupported')}
    curves = []
    proposals = []
    seen = set()

    def visit(node, fmt='', depth=0):
        if depth > 10:
            return
        if isinstance(node, list):
            for item in node:
                visit(item, fmt, depth + 1)
            return
        if not isinstance(node, dict):
            return
        fmt = str(node.get('format') or Path(str(node.get('file') or '')).suffix[1:] or fmt).upper()
        features = node.get('features')
        summary = node.get('summary')
        rows = dict(features) if isinstance(features, dict) else {}
        if isinstance(summary, dict):
            for key in buckets:
                if isinstance(summary.get(key), list):
                    for name in summary[key]:
                        if isinstance(name, str):
                            rows.setdefault(name, dict(status=key))
        for name, row in rows.items():
            if not isinstance(row, dict):
                continue
            status = str(row.get('status'))
            if status not in buckets or (fmt, name, status) in seen:
                continue
            seen.add((fmt, name, status))
            reason = REASONS.get(str(row.get('reason')), '')
            if not reason and status == 'unsupported':
                reason = '目标格式没有对应参数'
            label = tr(FEATURES.get(name, str(name).replace('_', ' ')))
            target = str(row.get('target_channel') or '') if status == 'approximated' else ''
            buckets[status].append(' · '.join(filter(None, (fmt, label, tr(reason), target))))
        suggested = node.get('curves')
        if isinstance(suggested, dict):
            for key, curve in suggested.items():
                if not isinstance(curve, dict) or type(curve.get('point_count')) is not int:
                    continue
                label = tr(FEATURES.get(key, str(key).replace('_', ' ')))
                proposal = ' · '.join(filter(None, (fmt, label, tr('建议采样点') + ' ' + str(curve['point_count']))))
                if proposal not in proposals:
                    proposals.append(proposal)
        density = node.get('expression_density')
        mode = str(node.get('curve_mode') or (density if isinstance(density, str) else node.get('mode')))
        if mode in MODES:
            text = ' · '.join(filter(None, (fmt, tr(MODES[mode]))))
            count = node.get('anchor_count', node.get('points_after'))
            tracks = node.get('tracks')
            stats = [item for track in (tracks if isinstance(tracks, list) else [])
                     if isinstance(track, dict) and isinstance(track.get('controls'), dict)
                     for item in track['controls'].values() if isinstance(item, dict)
                     and type(item.get('points_before')) is int and type(item.get('points_after')) is int]
            if stats:
                before = sum(item['points_before'] for item in stats)
                count = sum(item['points_after'] for item in stats)
                node = dict(node, points_before=before)
                if before and before > count:
                    node['reduction_ratio'] = 1 - count / before
            if type(count) is int:
                before = node.get('points_before')
                text += ' · ' + tr('控制点') + ' ' + (f'{before} → ' if type(before) is int else '') + str(count)
            ratio = node.get('reduction_ratio', node.get('compression_ratio'))
            if type(ratio) in (int, float) and 0 <= ratio <= 1:
                text += ' · ' + tr('压缩率') + f' {ratio:.0%}'
            if text not in curves:
                curves.append(text)
        for key, child in node.items():
            if key in ('projects', 'outputs', 'capability_negotiation', 'tuning_receipt', 'expression_proposal',
                       'reference_dynamics', 'native_reference', 'expression_density', 'tracks', 'controls',
                       'tuning_transaction', 'primary', 'reference', 'expression', 'parameters',
                       'curve_receipts', 'detail', 'receipt', 'report', 'stats', 'curves', 'options'):
                visit(child, fmt, depth + 1)
            elif key in ('svp', 'ustx', 'vpr', 'vprx', 'vsqx', 'acep', 'acep2', 'ufdata'):
                visit(child, key.upper(), depth + 1)

    for value in (tuning_receipt, capability_negotiation, expression_proposal, report):
        visit(value)
    parts = []
    if buckets['direct']:
        parts.append(tr('直接写入 {0} 项').format(len(buckets['direct'])))
    if buckets['approximated']:
        parts.append(tr('近似映射 {0} 项').format(len(buckets['approximated'])))
    if buckets['unsupported']:
        parts.append(tr('暂不支持 {0} 项').format(len(buckets['unsupported'])))
    curve_summary = next((c for c in curves if '→' not in c or c.split('→')[0].strip().split()[-1] != c.split('→')[1].strip().split()[0]), curves[0] if curves else '')
    return dict(available=bool(curves or proposals or any(buckets.values())), curves=curves,
                proposals=proposals, summary=' · '.join(parts), curve_summary=curve_summary, **buckets)


def load_receipt(job, receipt=None):
    try:
        report = read_json(Path(job) / 'exports/report.json') if job else {}
    except (RecursionError, TypeError, ValueError):
        report = {}
    stored = {}
    if job:
        from .project_state import PROJECT_FILE
        try:
            stored = read_json(Path(job) / PROJECT_FILE).get('tuning', {})
        except (RecursionError, TypeError, ValueError):
            stored = {}
    return negotiation_summary(report, tuning_receipt=[receipt, stored])
