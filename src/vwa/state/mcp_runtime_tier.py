"""Read-only desktop discovery and MCP capability policy."""
import os
from pathlib import Path
import sys

from vwa import APP_ROOT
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
    if not explicit and os.name == 'nt':
        roots.extend(Path(os.environ[key]) / 'VWA' for key in ('LOCALAPPDATA', 'ProgramFiles')
                     if os.getenv(key))
        roots.extend((Path('C:/VWA'), Path('D:/VWA')))
    for base in roots:
        for root in (base, base / 'current'):
            if ((root / 'src/vwa/mcp/server.py').is_file()
                    and any((root / name).is_file() for name in PYTHONS)):
                return root.resolve()
    return None


def detect_runtime_tier():
    # An adjacent installation cannot supply modules to an isolated uvx process.
    root = desktop_root()
    if root == APP_ROOT and any((root / name).resolve() == Path(sys.executable).resolve()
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
    if name == 'convert_score_project' and export_runtime(APP_ROOT) is None:
        return 'LibreSVIP'
    if tier == LIGHT and (name in DESKTOP_TOOLS or name == 'song_ops' and action in DESKTOP_ACTIONS):
        return FULL
    return None


def require(tier, name, action=None):
    component = required_component(tier, name, action)
    if component:
        raise RuntimeRequiredError(component)


def capabilities(tier, tools, actions):
    from vwa.tuning.note_edit_engine import NOTE_OPERATIONS
    from vwa.tuning.score_edit_engine import CURVES

    blocked = [name for name in tools if required_component(tier, name)]
    return dict(runtime_tier=tier, desktop_detected=desktop_root() is not None,
                available_tools=[name for name in tools if name not in blocked],
                desktop_required_tools=blocked,
                available_song_actions=[a for a in actions if not required_component(tier, 'song_ops', a)],
                desktop_required_song_actions=sorted(DESKTOP_ACTIONS) if tier == LIGHT else [],
                edit_note_ops=sorted(NOTE_OPERATIONS),
                edit_curve_ops=sorted(CURVES))
