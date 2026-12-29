"""Read-only desktop discovery and MCP capability policy."""
import os
from pathlib import Path
import sys

from vwa import APP_ROOT, resolve_layout_roots
from vwa.formats.conversion_registry import export_runtime

LIGHT = 'lightweight_score'
FULL = 'desktop_full'
DESKTOP_TOOLS = frozenset({
    'run_preparation', 'export_mixdown', 'analyze_and_correct_chorus',
    'package_delivery', 'chorus_ops',
})
DESKTOP_ACTIONS = frozenset({
    'inspect_mixdown', 'diff_mixdown', 'update_mixdown_and_render',
    'preview_contact_sheet', 'apply_tuning',
    'distill_style_card', 'inject_reference_to_score', 'diff_rendered_vocal',
})
PYTHONS = ('dependencies/vocal2midi/python/python.exe', 'runtime/python/python.exe')


def desktop_root():
    explicit = os.getenv('VWA_DESKTOP_ROOT')
    roots = [Path(explicit).expanduser()] if explicit else [APP_ROOT]
    if not explicit:
        exe = Path(sys.executable).resolve()
        for name in PYTHONS:
            if exe.match(name):
                roots.insert(0, exe.parents[len(Path(name).parts) - 1])
    if not explicit and os.name == 'nt':
        roots.extend(Path(os.environ[key]) / 'VWA' for key in ('LOCALAPPDATA', 'ProgramFiles')
                     if os.getenv(key))
        roots.extend((Path('C:/VWA'), Path('D:/VWA')))
    for base in roots:
        layout = resolve_layout_roots(base, env={})
        for root in (layout.app_root, base / 'app', base / 'current'):
            if ((root / 'src/vwa/mcp/server.py').is_file()
                    and any((root / name).is_file() for name in PYTHONS)):
                return root.resolve()
    return None


def detect_runtime_tier():
    # An adjacent installation cannot supply modules to an isolated uvx process.
    root = desktop_root()
    if root and any((root / name).is_file() and (root / name).resolve() == Path(sys.executable).resolve()
                    for name in PYTHONS):
        return FULL
    return LIGHT


class RuntimeRequiredError(RuntimeError):
    def __init__(self, required_component):
        self.code = self.error_code = 'RUNTIME_REQUIRED'
        self.runtime_tier = LIGHT
        self.required_component = required_component
        self.release_url = 'https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest'
        self.recommended_installer = 'VWA-Setup-x64.exe'
        self.install_guidance = (f'Use the Windows VWA desktop MCP server with {required_component}. '
                                 'Run tools/Setup-AgentMCP.ps1 -Check in the installation directory. '
                                 'If needed, manually install VWA-Setup-<version>-x64.exe from the latest release.')
        self.never_auto_download = True
        super().__init__(self.install_guidance)


def required_component(tier, name, action=None):
    if name == 'convert_score_project' and export_runtime(desktop_root() or APP_ROOT) is None:
        return 'LibreSVIP'
    if tier == LIGHT and (name in DESKTOP_TOOLS or name == 'song_ops' and action in DESKTOP_ACTIONS):
        return FULL
    return None


def require(tier, name, action=None):
    component = required_component(tier, name, action)
    if component:
        raise RuntimeRequiredError(component)


def check_tool_capabilities(name, payload=None):
    """Evaluate desktop component readiness for an MCP tool call via CapabilityRegistry."""
    from vwa.app.capability_inventory import probe_inventory
    from vwa.app.capability_registry import DEFAULT_CAPABILITY_REGISTRY, CapabilityRequest, Requirement

    if name == 'run_preparation' and isinstance(payload, dict):
        from vwa.preparation.preparation_capabilities import evaluate_preparation, preparation_request
        stages = {'audio', 'separation', 'midi', 'exports'}
        if payload.get('imported_stems') or payload.get('voice_mode') == 'import':
            stages.discard('separation')
        if payload.get('target') == 'separation':
            stages.discard('midi')
            stages.discard('exports')
        req = preparation_request(payload, stages)
        inv = probe_inventory(r.component_id for r in req.requirements)
        return evaluate_preparation(payload, stages, inv).to_dict()
    if name == 'analyze_and_correct_chorus':
        req = CapabilityRequest('chorus', 'analyze', (Requirement('rmvpe', stage='chorus'),))
        inv = probe_inventory(('rmvpe',))
        return DEFAULT_CAPABILITY_REGISTRY.plan(req, inv).to_dict()
    if name == 'export_mixdown':
        req = CapabilityRequest('mixdown', 'export', (Requirement('ffmpeg', stage='mixdown'),))
        inv = probe_inventory(('ffmpeg',))
        return DEFAULT_CAPABILITY_REGISTRY.plan(req, inv).to_dict()
    if name == 'convert_score_project':
        req = CapabilityRequest('converter', 'convert', (Requirement('export_engine', stage='convert'),))
        inv = probe_inventory(('export_engine',))
        return DEFAULT_CAPABILITY_REGISTRY.plan(req, inv).to_dict()
    return None


def diagnostics_summary(scope, server_version):
    from vwa.app.common import output_directory

    jobs = scope.jobs_dir or output_directory()
    exchange = scope.exchange_root
    root = desktop_root()
    operations = []
    world = False
    components_ready = {}
    if scope.tier == FULL:
        from vwa.analysis.expression_component import status
        from vwa.app.capability_inventory import probe_inventory
        from vwa.app.operation_diagnostics import journal_for, support_lines
        from vwa.app.updater import current_version

        world = bool(status().get('ready'))
        operations = list(support_lines(journal_for().history()))
        server_version = current_version()
        try:
            inv = probe_inventory(('ffmpeg', 'export_engine', 'duality_kara2', 'uvr_inst', 'game', 'rmvpe', 'tifa', 'romaji_asr', 'kashi_g2p', 'chinese'))
            components_ready = {cid: (h.state == 'ready') for cid, h in inv.items()}
        except (OSError, ValueError, RuntimeError):
            components_ready = {}

    def writable(path):
        while path and not path.exists() and path != path.parent:
            path = path.parent
        return bool(path and path.is_dir() and os.access(path, os.W_OK))

    return dict(scope.capabilities(), version=server_version, operations=operations,
                effective_jobs_dir=str(jobs), effective_exchange_root=str(exchange) if exchange else None,
                app_root=str(APP_ROOT), desktop_root=str(root) if root else None,
                world_ready=world, export_runtime_ready=export_runtime(root or APP_ROOT) is not None,
                components_ready=components_ready,
                writable_check=dict(jobs_dir=writable(jobs), exchange_root=writable(exchange)))


def capabilities(tier, tools, actions):
    from vwa.tuning import style_catalog
    from vwa.tuning.note_edit_engine import NOTE_OPERATIONS
    from vwa.tuning.score_edit_engine import CURVES

    blocked = [name for name in tools if required_component(tier, name)]
    return dict(runtime_tier=tier, desktop_detected=desktop_root() is not None,
                available_tools=[name for name in tools if name not in blocked],
                desktop_required_tools=blocked,
                available_song_actions=[a for a in actions if not required_component(tier, 'song_ops', a)],
                desktop_required_song_actions=sorted(DESKTOP_ACTIONS) if tier == LIGHT else [],
                built_in_styles=list(style_catalog.VISIBLE_STYLES),
                op_schemas=dict(edit_notes={
                    'update': 'note_id, patch {onset_s?, duration_s?, pitch?, lyric?, ...editable_fields}',
                    'add': 'placement_id, note {onset_s, duration_s, pitch, lyric?}',
                    'delete': 'note_ids', 'split': 'note_id, at', 'merge': 'note_ids, pitch_policy?',
                    'duplicate': 'note_ids, offset', 'transpose': 'note_ids, semitones',
                    'quantize': 'note_ids, grid', 'fill_lyrics': 'note_ids, tokens',
                    'assign_takes': 'note_ids, take_ids', 'set_lock': 'note_ids, locked, fields?',
                    'detach_group': 'placement_id',
                }, edit_curves={
                    op: 'curve_id or placement_id + channel, ' + (
                        'start, end, clear_mode?' if op == 'clear_region' else
                        'start?, end?, tolerance?, max_points_per_note?' if op == 'decimate_curve' else
                        'start, end, scale?, delta?' if op in ('nudge_region', 'shape_phrase', 'refit_sparse') else
                        'anchors [{time, value}], start?, end?') for op in sorted(CURVES)
                }),
                edit_note_ops=sorted(NOTE_OPERATIONS),
                edit_curve_ops=sorted(CURVES))
