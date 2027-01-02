"""Stage score services only, then build with the setuptools PEP 517 backend."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 2 * 1024 * 1024
MODULES = {
    'mcp': 'server',
    'formats': 'acep_adapter acep_curve_codec conversion_registry curve_codec edit_bindings edit_ir '
               'export_receipts host_capabilities libresvip_compat lyrics_io midi_io musicxml_io music_timing '
               'project_convert_compat project_convert_postprocess project_convert_service project_convert_stages project_convert_worker project_exports project_io '
               'project_score_reader score_contract score_ir score_model svp_adapter svp_curve_codec ustx_adapter '
               'ustx_curve_codec ustx_tuning vocaloid_curve_codec vocaloid_english vocaloid_pitch vprx_adapter '
               'vpr_adapter vsqx_adapter xml_engine',
    'tuning': 'tone_rescue harmony_generator harmony_native curve_edit_engine curve_evaluator curve_fit curve_follow desktop_score edit_plan edit_policy '
              'expression_proposal lyric_alignment_diff note_edit_engine note_field_specs preset_documents '
              'score_edit_engine style_catalog style_helpers style_measurement style_patch style_pitch '
              'style_presets tuning_clock tuning_engine tuning_execution tuning_expression_helpers tuning_native '
              'tuning_native_pitch tuning_note_detail tuning_pitch_layer tuning_pitch_math tuning_plan_core '
              'tuning_project_identity tuning_score_edits tuning_sources tuning_workflow tuning_workflow_expression '
              'tuning_workflow_handoff vocal_expression vocal_partition vocal_timbre',
    'app': 'common contracts endpoints i18n multi_file_commit process_control runtime_deps runtime_devices vwa_io vwa_net vwa_paths worker_runner vwa_config',
    'state': 'host_finalizer legacy_reader mcp_runtime_tier preset_sqlite_store preset_store project_state '
             'song_commands song_edit_contract song_edit_service song_ops_service song_whitebox_ops '
             'task_contract task_index task_store ui_state',
    'analysis': 'diatonic audio_primitives expression_component phrase_segmenter pitch_accuracy score_matching '
                'tone_alignment transcription_quality vocal_analyzer vocal_structure voice_roles',
    'preparation': 'artifact_cache lyrics_sources preparation_languages separation_artifacts workflow workflow_graph',
}


def sources():
    root = ROOT / 'src/vwa'
    yield root / '__init__.py'
    for folder, names in MODULES.items():
        for name in ['__init__', *names.split()]:
            yield root / folder / f'{name}.py'


def stage(directory):
    for filename in ('pyproject.toml', 'README.md'):
        shutil.copyfile(ROOT / 'packaging/vwa-mcp' / filename, directory / filename)
    for source in sources():
        target = directory / source.relative_to(ROOT / 'src')
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def validate_wheel(path):
    if path.stat().st_size >= LIMIT:
        raise ValueError('Wheel must be smaller than 2 MiB')
    expected = {p.relative_to(ROOT / 'src').as_posix() for p in sources()}
    with ZipFile(path) as archive:
        files = set(archive.namelist())
        extra = files - expected
        if expected - files or any(not name.startswith('vwa_mcp-') or '.dist-info/' not in name
                                   or name.split('/')[-1] not in {'WHEEL', 'RECORD', 'METADATA',
                                                                 'entry_points.txt', 'top_level.txt'}
                                   for name in extra):
            raise ValueError('Unexpected wheel contents')


def build(out_dir):
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        directory = Path(tmp)
        stage(directory)
        subprocess.run([sys.executable, '-B', '-c',
                        "from setuptools.build_meta import build_wheel; build_wheel('dist')"],
                       cwd=directory, check=True, stdout=subprocess.DEVNULL)
        wheel, = (directory / 'dist').glob('*-py3-none-any.whl')
        validate_wheel(wheel)
        return Path(shutil.copyfile(wheel, out_dir / wheel.name))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out-dir', type=Path, default=Path('dist'))
    print(build(parser.parse_args().out_dir))
