"""Catalog integrity, split domain modules, and extractor tooling tests."""
import unittest
import json
import os
import re
import tempfile
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]


from tools import extract_i18n
from vwa.app import i18n


def _unique_json_object(pairs):
    keys = [key for key, _value in pairs]
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    assert not duplicates, 'Duplicate JSON keys: ' + ', '.join(duplicates)
    return dict(pairs)


_FORMAT_PLACEHOLDER = re.compile(r'\{(\d+)(?::[^}]*|![^}]*)?\}')
_PRINTF_PLACEHOLDER = re.compile(r'%(?:\d+\$)?[-+#0]*\d*(?:\.\d+)?[sdgfr]')
_QT_PLACEHOLDER = re.compile(r'%([1-9]\d*)')


def _placeholder_shape(text):
    return (
        sorted(_FORMAT_PLACEHOLDER.findall(text)),
        sorted(_PRINTF_PLACEHOLDER.findall(text)),
        sorted(_QT_PLACEHOLDER.findall(text)),
    )


class I18nTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert os.environ.get('BVWA_TESTING') == '1'

    def test_catalog_structure(self):
        # 1. Legacy monolithic files are gone; split domain modules exist symmetrically.
        i18n_root = APP / 'assets/i18n'
        for legacy in ('additions.json', 'en.json', 'ja.json'):
            assert not (i18n_root / legacy).exists(), f'Legacy file must not exist: {legacy}'
        assert (i18n_root / 'dynamic-allowlist.json').is_file()

        for language in ('en', 'ja'):
            lang_dir = i18n_root / language
            assert lang_dir.is_dir(), f'Missing directory: {lang_dir}'
            modules = sorted(p.stem for p in lang_dir.glob('*.json'))
            assert set(modules) == set(extract_i18n.DOMAIN_MODULES), (language, modules)

            seen_across = set()
            for mod in extract_i18n.DOMAIN_MODULES:
                mod_path = lang_dir / f'{mod}.json'
                raw_bytes = mod_path.read_bytes()
                assert not raw_bytes.startswith(b'\xef\xbb\xbf'), f'Unexpected UTF-8 BOM in {mod_path}'
                assert b'\r\n' not in raw_bytes, f'Unexpected CRLF line endings in {mod_path}'
                data = json.loads(raw_bytes.decode('utf-8'), object_pairs_hook=_unique_json_object)
                assert list(data.keys()) == sorted(data.keys()), f'Unsorted keys in {language}/{mod}.json'
                overlap = seen_across & set(data)
                assert not overlap, f'Cross-module duplicate keys in {language}/{mod}.json: {sorted(overlap)[:5]}'
                seen_across.update(data)
                for source, target in data.items():
                    assert isinstance(target, str) and target.strip(), (language, mod, source)
                    assert target.strip() != extract_i18n.TODO_SENTINEL, (language, mod, source)
                    assert _placeholder_shape(source) == _placeholder_shape(target), (language, mod, source, target)

            merged = i18n.catalog(language)
            assert len(merged) == len(seen_across) >= 2400, (language, len(merged))
            assert len(i18n._patterns(language)) <= 120, (language, len(i18n._patterns(language)))

        for mod in extract_i18n.DOMAIN_MODULES:
            en_keys = set(json.loads((i18n_root / 'en' / f'{mod}.json').read_text(encoding='utf-8')))
            ja_keys = set(json.loads((i18n_root / 'ja' / f'{mod}.json').read_text(encoding='utf-8')))
            assert en_keys == ja_keys, f'Module {mod}.json parity mismatch'

        assert i18n.catalog('zh-CN') == {}

    def test_language_isolation(self):
        # 2. Runtime isolation: loading 'en' never parses 'ja', and __TODO__ never leaks to UI.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            tmp_i18n = Path(temporary)
            (tmp_i18n / 'en').mkdir()
            (tmp_i18n / 'ja').mkdir()
            (tmp_i18n / 'en/common.json').write_text(
                json.dumps({'保存': 'Save', '待翻译': '__TODO__'}, ensure_ascii=False),
                encoding='utf-8',
            )
            (tmp_i18n / 'ja/common.json').write_text('{BROKEN JSON', encoding='utf-8')
            i18n.catalog.cache_clear()
            i18n._patterns.cache_clear()
            i18n._translate.cache_clear()
            try:
                with patch.object(i18n, '_root', tmp_i18n):
                    en_cat = i18n.catalog('en')
                    assert en_cat == {'保存': 'Save'}, en_cat
                    i18n.set_language('en')
                    assert i18n.tr('保存') == 'Save'
                    assert i18n.tr('待翻译') == '待翻译'
                    assert i18n.catalog('zh-CN') == {}
            finally:
                i18n.set_language('zh-CN')
                i18n.catalog.cache_clear()
                i18n._patterns.cache_clear()
                i18n._translate.cache_clear()

    def test_qml_extraction(self):
        # 3. QML extraction & dynamic pattern translation + allowlist preservation
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            root = Path(temporary)
            source = root / 'src/quick_ui'
            source.mkdir(parents=True)
            (source / 'Sample.qml').write_text(
                'Item {\n'
                ' property string direct: t("试听")\n'
                ' property string helper: page.t("准备 {0}")\n'
                ' property string qtText: qsTr("选中 %1 首").arg(count)\n'
                ' property string unrelated: helper_t("不要提取")\n'
                ' property var options: [{label:"备用视图"}]\n'
                ' // "注释不需要翻译"\n'
                '}\n',
                encoding='utf-8',
            )
            strings, _ = extract_i18n.extract_qml_strings(root / 'src')
            assert strings == {'src/quick_ui/Sample.qml': {'试听', '准备 {0}', '选中 %1 首'}}, strings
            dynamic, _ = extract_i18n.extract_qml_strings(root / 'src', include_literals=True)
            assert dynamic['src/quick_ui/Sample.qml'] == {'试听', '准备 {0}', '选中 %1 首', '不要提取', '备用视图'}, dynamic

        for language, expected in [('en', 'Verified 2 of 9 files'), ('ja', '検証済みファイル：2 / 9')]:
            i18n.set_language(language)
            assert i18n.tr('已核对 {0} / {1} 个文件', 2, 9) == expected
            assert i18n.tr('已核对 2 / 9 个文件') == expected
        i18n.set_language('en')
        assert i18n.tr('试音文件内容与校准预设不匹配：demo.wav') != '试音文件内容与校准预设不匹配：demo.wav'
        i18n.set_language('zh-CN')

    def test_sync_and_prune(self):
        # 4. --sync, __TODO__ rejection, --audit-unused, and --prune-unused in isolated temp workspace
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            root = Path(temporary)
            (root / 'src/vwa/tuning').mkdir(parents=True)
            (root / 'src/vwa/app').mkdir(parents=True)
            (root / 'assets/i18n/en').mkdir(parents=True)
            (root / 'assets/i18n/ja').mkdir(parents=True)
            (root / 'src/vwa/tuning/demo.py').write_text(
                "MSG = '源常量提示'\ndef f():\n    return tr('调音新文案')\n",
                encoding='utf-8',
            )
            (root / 'assets/i18n/dynamic-allowlist.json').write_text(
                json.dumps({'format': 1, 'keys': {'动态模板：{0}': {'domain': 'tuning'}}}, ensure_ascii=False),
                encoding='utf-8',
            )
            for lang in ('en', 'ja'):
                for mod in extract_i18n.DOMAIN_MODULES:
                    data = {}
                    if mod == 'tuning':
                        data = {
                            '源常量提示': f'{lang}-const',
                            '动态模板：{0}': f'{lang}-dyn {{0}}',
                            '已废弃旧键': f'{lang}-dead',
                        }
                    (root / 'assets/i18n' / lang / f'{mod}.json').write_text(
                        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + '\n',
                        encoding='utf-8',
                    )

            (root / 'tests').mkdir()
            (root / 'tests/test_demo.py').write_text("OLD = '已废弃旧键'", encoding='utf-8')
            sync_res = extract_i18n.sync_missing(root)
            assert sync_res['added_counts'] == {'en': 1, 'ja': 1}, sync_res
            assert sync_res['added_by_module']['en'] == {'tuning': 1}, sync_res

            en_tuning = json.loads((root / 'assets/i18n/en/tuning.json').read_text(encoding='utf-8'))
            assert en_tuning['调音新文案'] == '__TODO__'
            _, errs = extract_i18n.load_catalogs(root)
            assert any('__TODO__' in e for e in errs), errs

            # Fill translation and verify audit_unused catches only '已废弃旧键' (preserving const + allowlist)
            for lang in ('en', 'ja'):
                p = root / 'assets/i18n' / lang / 'tuning.json'
                d = json.loads(p.read_text(encoding='utf-8'))
                d['调音新文案'] = f'{lang}-tuning-new'
                p.write_text(json.dumps(d, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')

            unused = extract_i18n.audit_unused(root)
            assert unused['unused_keys'] == ['已废弃旧键'], unused
            pruned = extract_i18n.prune_unused(root)
            assert pruned['removed_counts'] == {'en': 1, 'ja': 1}, pruned
            assert extract_i18n.audit_unused(root)['unused_total_unique'] == 0
            rep = extract_i18n.audit_i18n(root)
            assert not rep['catalog_errors'] and rep['missing_counts'] == {'en': 0, 'ja': 0}

            # Cross-module duplicate rejection
            p_common = root / 'assets/i18n/en/common.json'
            p_common.write_text(json.dumps({'调音新文案': 'dup'}, ensure_ascii=False), encoding='utf-8')
            _, dup_errs = extract_i18n.load_catalogs(root)
            assert any('Duplicate key across modules' in e for e in dup_errs), dup_errs

    def test_component_labels(self):
        # 5. Component summaries and state labels enter QML through the catalogue model.
        from vwa.app import component_operations
        for language in ('en', 'ja'):
            translated = i18n.catalog(language)
            localized = [
                *component_operations._CATEGORIES.values(),
                *component_operations._STATUS_TEXT.values(),
                *(record[2] for record in component_operations._COMPONENTS.values()),
                '文件缺失', '文件大小不符', 'SHA-256 不符', '无法读取文件',
            ]
            assert all(text in translated and translated[text] != text for text in localized), (
                language,
                [text for text in localized if text not in translated or translated[text] == text],
            )

        audit = extract_i18n.audit_i18n(APP)
        assert not audit['catalog_errors'], audit['catalog_errors']
        assert audit['missing_counts'] == {'en': 0, 'ja': 0}, audit['missing_by_file']
        assert extract_i18n.audit_unused(APP)['unused_total_unique'] == 0
        print('PASS: split domain i18n catalogs, __TODO__ rejection, sync/prune, and zero missing/unused keys')


if __name__ == '__main__':
    unittest.main()
