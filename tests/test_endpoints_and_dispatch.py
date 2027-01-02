"""Pure-Python L0 tests for centralized external endpoints and declarative dispatch tables."""
from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
from pathlib import Path
import sys
import unittest
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vwa.app import endpoints, support_info, updater
from vwa.delivery import jizura_studio
from vwa.mixdown.mixdown_workspace_state import (
    MixdownWorkspaceState,
    _READONLY_TRACK_FIELDS,
    _TRACK_FIELD_SPECS,
)
from vwa.preparation import (
    bilibili_session,
    dereverb_analysis,
    download_sources,
    lyrics_sources,
    media_acquisition,
)
from vwa.preparation.preparation_commands import (
    PreparationDraft,
    _DRAFT_ATTR_UPDATERS,
    _EDIT_FIELD_SPECS,
)
from vwa.state.workspace_settings import (
    SettingsState,
    _BOOL as SETTINGS_BOOL,
    _CHOICES as SETTINGS_CHOICES,
    _SETTINGS_FIELD_SPECS,
)


CONSUMER_REL_PATHS = (
    'src/vwa/preparation/download_sources.py',
    'src/vwa/preparation/dereverb_analysis.py',
    'src/vwa/preparation/bilibili_session.py',
    'src/vwa/preparation/media_acquisition.py',
    'src/vwa/preparation/lyrics_sources.py',
    'src/vwa/delivery/jizura_studio.py',
    'src/vwa/app/updater.py',
    'src/vwa/app/support_info.py',
)

# Inbound HTML sanitization regex in jizura_studio.py is a pattern matcher, not an outbound endpoint.
_ALLOWED_REGEX_URL_CONSTANTS = frozenset({
    ('src/vwa/delivery/jizura_studio.py', '_GOOGLE_FONTS_LINK_RE'),
})


def _max_elif_branches(func_node: ast.FunctionDef) -> int:
    best = 0
    for child in ast.walk(func_node):
        if isinstance(child, ast.If):
            depth = 1
            cur = child
            while len(cur.orelse) == 1 and isinstance(cur.orelse[0], ast.If):
                depth += 1
                cur = cur.orelse[0]
            best = max(best, depth)
    return best


class TestEndpointsSSOT(unittest.TestCase):
    def test_endpoints_module_is_pure_stdlib_leaf_and_compact(self):
        path = SRC / 'vwa' / 'app' / 'endpoints.py'
        text = path.read_text(encoding='utf-8')
        self.assertLessEqual(len(text.splitlines()), 250)
        tree = ast.parse(text, filename=str(path))
        stdlib = sys.stdlib_module_names
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split('.')[0]
                    self.assertIn(top, stdlib, f'Non-stdlib import in endpoints.py: {alias.name}')
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, 'Relative imports forbidden in endpoints.py')
                top = (node.module or '').split('.')[0]
                self.assertIn(top, stdlib, f'Non-stdlib from-import in endpoints.py: {node.module}')
                self.assertNotEqual(top, 'vwa')

    def test_all_registered_urls_are_valid_https_and_clean(self):
        urls = endpoints.all_endpoint_urls()
        self.assertGreaterEqual(len(urls), 20)
        for label, url in urls.items():
            self.assertIsInstance(url, str, label)
            self.assertTrue(url.startswith('https://'), f'{label} must be https://: {url!r}')
            self.assertEqual(url, url.strip(), f'{label} has surrounding whitespace')
            self.assertFalse(any(ord(ch) <= 32 or ord(ch) == 127 for ch in url), f'{label} has whitespace/control char')
            parsed = urlsplit(url)
            self.assertEqual(parsed.scheme, 'https', label)
            self.assertTrue(parsed.hostname and '.' in parsed.hostname, f'{label} invalid host: {url!r}')

    def test_endpoint_groups_are_frozen_and_helpers_format_exact_urls(self):
        with self.assertRaises(FrozenInstanceError):
            endpoints.GITHUB.releases_url = 'https://example.invalid'  # type: ignore[misc]
        self.assertEqual(
            endpoints.bilibili_video_url('BV1xx411c7mD'),
            'https://www.bilibili.com/video/BV1xx411c7mD/',
        )
        self.assertEqual(
            endpoints.netease_song_url('123456'),
            'https://music.163.com/song?id=123456',
        )

    def test_consumer_backward_compatible_aliases_match_endpoints(self):
        self.assertEqual(updater.REPO, endpoints.GITHUB_REPO)
        self.assertEqual(updater.RELEASES, endpoints.GITHUB.releases_url)
        self.assertEqual(updater.API, endpoints.GITHUB.releases_api_url)
        self.assertEqual(updater.CHANNELS_TAG, endpoints.CHANNELS_TAG)
        self.assertEqual(updater.CHANNELS_NAME, endpoints.CHANNELS_NAME)
        self.assertEqual(updater.CHANNELS_URL, endpoints.GITHUB.channels_url)
        self.assertEqual(updater.MODELSCOPE_CHANNELS_URL, endpoints.MODELSCOPE.channels_url)
        self.assertEqual(updater.MODELSCOPE_RELEASES, endpoints.MODELSCOPE.releases_url)

        self.assertEqual(support_info.WEBSITE_URL, endpoints.SUPPORT.website_url)
        self.assertEqual(support_info.FEEDBACK_BASE_URL, endpoints.SUPPORT.feedback_base_url)
        self.assertEqual(support_info.FEEDBACK_URL, endpoints.SUPPORT.feedback_base_url)
        self.assertEqual(support_info.GITHUB_REPO_URL, endpoints.GITHUB.repo_url)
        self.assertEqual(support_info.GITHUB_FEEDBACK_URL, endpoints.GITHUB.feedback_url)

        self.assertEqual(download_sources.PYPI_PREFIXES['pypi-tuna'], endpoints.DOWNLOAD_MIRRORS.pypi_tuna)
        self.assertEqual(download_sources.PYPI_PREFIXES['pypi-aliyun'], endpoints.DOWNLOAD_MIRRORS.pypi_aliyun)
        self.assertEqual(download_sources.PYTORCH_PREFIX, endpoints.DOWNLOAD_MIRRORS.pytorch_sjtu)
        self.assertEqual(download_sources._USTC_PYPI, endpoints.DOWNLOAD_MIRRORS.pypi_ustc)
        self.assertEqual(download_sources._GITHUB_PREFIXES['gitproxy'], endpoints.DOWNLOAD_MIRRORS.gitproxy)
        self.assertEqual(download_sources._GITHUB_PREFIXES['gh-proxy'], endpoints.DOWNLOAD_MIRRORS.gh_proxy)
        self.assertEqual(download_sources._ROFORMER_HF, endpoints.DOWNLOAD_MIRRORS.roformer_hf_base)
        self.assertEqual(download_sources._ROFORMER_RELEASE, endpoints.DOWNLOAD_MIRRORS.roformer_github_release_base)

        self.assertEqual(dereverb_analysis.MODEL_SPEC['url'], endpoints.MODELSCOPE.foxjoy_model_url)
        self.assertEqual(dereverb_analysis.MODEL_SPEC['mirrors'][1]['url'], endpoints.MODELSCOPE.foxjoy_model_upstream_url)
        self.assertEqual(dereverb_analysis.META_SPEC['url'], endpoints.MODELSCOPE.foxjoy_meta_url)
        self.assertEqual(dereverb_analysis.META_SPEC['mirrors'][1]['url'], endpoints.MODELSCOPE.foxjoy_meta_upstream_url)

        self.assertEqual(bilibili_session.BILIBILI_HEADERS['Referer'], endpoints.BILIBILI.referer)
        self.assertEqual(media_acquisition.HEADERS['Referer'], endpoints.BILIBILI.referer)
        self.assertEqual(jizura_studio.JIZURA_SPEC['url'], endpoints.MODELSCOPE.jizura_archive_url)
        self.assertEqual(jizura_studio.JIZURA_SPEC['mirrors'][0]['url'], endpoints.MODELSCOPE.jizura_archive_url)

        # Verify lyrics_sources outbound request builder uses endpoints.NETEASE
        seen = {}

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _limit):
                return b'{"code": 200, "result": {"songs": []}}'

        def _fake_open(req, timeout=15):
            seen['url'] = req.full_url
            seen['referer'] = req.get_header('Referer')
            return _FakeResp()

        lyrics_sources.request_api('cloudsearch/get/web', {'s': 'test'}, opener=_fake_open)
        self.assertTrue(seen['url'].startswith(endpoints.NETEASE.base_url + 'api/cloudsearch/pc?'))
        self.assertEqual(seen['referer'], endpoints.NETEASE.referer)

    def test_zero_hardcoded_https_outbound_urls_in_migrated_consumers(self):
        offenders = []
        for rel in CONSUMER_REL_PATHS:
            path = ROOT / rel
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            # Track top-level regex assignment names allowed as inbound pattern matchers.
            allowed_nodes: set[int] = set()
            for stmt in tree.body:
                if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                    if (rel, stmt.targets[0].id) in _ALLOWED_REGEX_URL_CONSTANTS:
                        for sub in ast.walk(stmt.value):
                            allowed_nodes.add(id(sub))
            for node in ast.walk(tree):
                if id(node) in allowed_nodes:
                    continue
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and 'https://' in node.value:
                    offenders.append(f'{rel}:{node.lineno}: {node.value!r}')
        self.assertEqual(offenders, [], f'Hardcoded https:// literals remain: {offenders}')


class TestDeclarativeDispatchTables(unittest.TestCase):
    def test_dispatch_methods_eliminated_long_elif_chains(self):
        targets = (
            ('src/vwa/state/workspace_settings.py', 'save'),
            ('src/vwa/preparation/preparation_commands.py', 'edit'),
            ('src/vwa/mixdown/mixdown_workspace_state.py', 'set_track'),
        )
        for rel, fn_name in targets:
            tree = ast.parse((ROOT / rel).read_text(encoding='utf-8'))
            fn = next(
                (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == fn_name),
                None,
            )
            self.assertIsNotNone(fn, f'Missing {rel}:{fn_name}')
            depth = _max_elif_branches(fn)
            self.assertLessEqual(depth, 3, f'{rel}:{fn_name} still has {depth}-way if/elif chain')

    def test_workspace_settings_save_dispatch_table(self):
        expected_keys = (
            set(SETTINGS_CHOICES)
            | set(SETTINGS_BOOL)
            | {'ui_scale', 'cpu_threads', 'mcp_exchange_dir', 'proxy_url', 'download_source', 'dml_adapter'}
        )
        self.assertEqual(set(_SETTINGS_FIELD_SPECS), expected_keys)

        state = SettingsState([('自动选择', 'auto'), ('官方源直连', 'direct')])
        saved: list[dict] = []

        # Changing theme persists and updates state; repeating is a no-op returning False.
        next_theme = 'light' if state.values['theme'] != 'light' else 'dark'
        self.assertTrue(state.save('theme', next_theme, persist=saved.append))
        self.assertFalse(state.save('theme', next_theme, persist=saved.append))
        self.assertEqual(saved[-1], {'theme': next_theme})

        # Bool is rejected on choice and int fields.
        with self.assertRaises(ValueError):
            state.save('download_workers', True, persist=saved.append)
        with self.assertRaises(ValueError):
            state.save('ui_scale', True, persist=saved.append)
        with self.assertRaises(ValueError):
            state.save('ui_scale', 50, persist=saved.append)

        # ui_scale & cpu_threads valid values
        target_scale = 125 if state.values.get('ui_scale') != 125 else 150
        self.assertTrue(state.save('ui_scale', target_scale, persist=saved.append))
        self.assertEqual(state.values['ui_scale'], target_scale)

        target_threads = 4 if state.values.get('cpu_threads') != 4 else 8
        self.assertTrue(state.save('cpu_threads', target_threads, persist=saved.append))
        self.assertEqual(state.values['cpu_threads'], target_threads)

        # dml_adapter coercion
        self.assertTrue(state.save('dml_adapter', ' 2 ', persist=saved.append))
        self.assertEqual(state.values['dml_adapter'], 2)
        self.assertTrue(state.save('dml_adapter', '', persist=saved.append))
        self.assertEqual(state.values['dml_adapter'], 'auto')
        with self.assertRaises(ValueError):
            state.save('dml_adapter', -1, persist=saved.append)

        # proxy_url validation
        self.assertTrue(state.save('proxy_url', ' http://127.0.0.1:7890 ', persist=saved.append))
        self.assertEqual(state.values['proxy_url'], 'http://127.0.0.1:7890')
        with self.assertRaises(ValueError):
            state.save('proxy_url', 'ftp://127.0.0.1:21', persist=saved.append)
        with self.assertRaises(ValueError):
            state.save('proxy_url', 'http://127.0.0.1:7890/bad', persist=saved.append)

        # mcp_exchange_dir rejects relative and UNC paths
        with self.assertRaises(ValueError):
            state.save('mcp_exchange_dir', 'relative/dir', persist=saved.append)
        with self.assertRaises(ValueError):
            state.save('mcp_exchange_dir', r'\\server\share', persist=saved.append)

        # download_source checked against state.sources
        with self.assertRaises(ValueError):
            state.save('download_source', 'unknown-source', persist=saved.append)

        # Unknown key raises exact error
        with self.assertRaisesRegex(ValueError, '未知的设置选项'):
            state.save('nonexistent_setting', 1, persist=saved.append)

    def test_preparation_draft_edit_dispatch_table(self):
        self.assertEqual(set(_DRAFT_ATTR_UPDATERS), {'voice_mode', 'separator_model', 'roformer_device'})
        self.assertIn('midi_steps', _EDIT_FIELD_SPECS)
        self.assertIn('cpu_threads', _EDIT_FIELD_SPECS)
        self.assertIn('project_formats', _EDIT_FIELD_SPECS)

        draft = PreparationDraft()
        # midi_steps integer-float coercion
        d1 = draft.edit('midi_steps', 32.0)
        self.assertEqual(d1.fields['midi_steps'], 32)
        self.assertEqual(d1.revision, draft.revision + 1)
        with self.assertRaises(ValueError):
            draft.edit('midi_steps', True)

        # separator_model + voice_mode cross-clamping (duality_karaoke -> duality on single)
        d2 = draft.edit('separator_model', 'duality_karaoke')
        self.assertEqual(d2.separator_model, 'duality_karaoke')
        d3 = d2.edit('voice_mode', 'single')
        self.assertEqual(d3.voice_mode, 'single')
        self.assertEqual(d3.separator_model, 'duality')
        # Re-selecting duality_karaoke while single stays clamped to duality (no-op)
        d4 = d3.edit('separator_model', 'duality_karaoke')
        self.assertIs(d4, d3)

        # Export formats normalized in registry order
        d5 = draft.edit('audio_formats', ['ogg', 'wav'])
        self.assertEqual(d5.fields['audio_formats'], ['wav', 'ogg'])

        # cpu_threads clamping and negative rejection
        d6 = draft.edit('cpu_threads', 999999)
        self.assertGreaterEqual(d6.fields['cpu_threads'], 64)
        with self.assertRaises(ValueError):
            draft.edit('cpu_threads', -1)

        # Side effects: export_pitch toggles expression_tier; lyrics clears lyric_reference
        d7 = draft.edit('export_pitch', False)
        self.assertEqual(d7.fields['expression_tier'], 'notes_only')
        d8 = draft.edit('lyrics', 'hello world')
        self.assertEqual(d8.fields['reference_mode'], 'local')
        self.assertIsNone(d8.lyric_reference)

        # Unknown key raises exact error
        with self.assertRaisesRegex(ValueError, '未知的准备选项'):
            draft.edit('no_such_field', 1)

    def test_mixdown_set_track_dispatch_table_and_fx_persistence(self):
        self.assertEqual(_READONLY_TRACK_FIELDS, frozenset(('id', 'label', 'path')))
        self.assertEqual(
            set(_TRACK_FIELD_SPECS),
            {'gain', 'pan', 'offset', 'send', 'deess_enabled', 'deess_strength', 'muted', 'solo', 'name'},
        )

        state = MixdownWorkspaceState()
        # Clamping & numeric validation
        self.assertTrue(state.set_track('vocal-1', 'gain', 99.0))
        self.assertEqual(state.tracks[0]['gain'], 24.0)
        self.assertTrue(state.set_track('vocal-1', 'pan', -5.0))
        self.assertEqual(state.tracks[0]['pan'], -1.0)
        self.assertTrue(state.set_track('instrumental', 'offset', 700.0))
        self.assertEqual(state.tracks[1]['offset'], 600.0)

        # Vocal-only constraints
        self.assertTrue(state.set_track('vocal-1', 'send', 0.45))
        self.assertEqual(state.tracks[0]['send'], 0.45)
        self.assertTrue(state.set_track('vocal-1', 'deess_enabled', True))
        self.assertTrue(state.set_track('vocal-1', 'deess_strength', 0.8))
        with self.assertRaisesRegex(ValueError, '混响发送仅作用于歌声轨'):
            state.set_track('instrumental', 'send', 0.5)
        with self.assertRaisesRegex(ValueError, '柔化齿音仅作用于歌声轨'):
            state.set_track('instrumental', 'deess_enabled', True)
        with self.assertRaisesRegex(ValueError, '柔化齿音仅作用于歌声轨'):
            state.set_track('instrumental', 'deess_strength', 0.5)

        # Booleans, text truncation, read-only & unknown fields
        self.assertTrue(state.set_track('vocal-1', 'muted', True))
        self.assertTrue(state.set_track('vocal-1', 'solo', False))
        with self.assertRaises(ValueError):
            state.set_track('vocal-1', 'muted', 1)
        self.assertTrue(state.set_track('vocal-1', 'name', 'x' * 600))
        self.assertEqual(len(state.tracks[0]['name']), 512)
        with self.assertRaises(ValueError):
            state.set_track('vocal-1', 'name', 123)
        for ro in ('id', 'label', 'path'):
            with self.assertRaisesRegex(ValueError, 'read-only'):
                state.set_track('vocal-1', ro, 'x')
        with self.assertRaisesRegex(ValueError, 'unknown track field'):
            state.set_track('vocal-1', 'unknown_key', 1)

        # Invariant mixdown.per_track_fx_persistence: set_track never drops bypass/fx & preset round-trips
        state.set_track_effect('vocal-1', 'bypass', True)
        state.set_track_effect('vocal-1', 'threshold', -24.0)
        state.set_track_effect('instrumental', 'lowCut', 120.0)
        state.set_track('vocal-1', 'gain', -3.0)
        self.assertTrue(state.tracks[0]['bypass'])
        self.assertEqual(state.tracks[0]['fx']['threshold'], -24.0)

        snap = state.preset_state()
        restored = MixdownWorkspaceState()
        restored.write_preset_state(snap)
        self.assertEqual(restored.tracks[0]['fx']['threshold'], -24.0)
        self.assertEqual(restored.tracks[0]['send'], 0.45)
        self.assertTrue(restored.tracks[0]['deess_enabled'])
        self.assertEqual(restored.tracks[0]['deess_strength'], 0.8)
        self.assertEqual(restored.tracks[1]['fx']['lowCut'], 120.0)


def main():
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)


if __name__ == '__main__':
    main()
