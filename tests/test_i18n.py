"""Catalog integrity for the shared translation assets."""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
assert os.environ.get('BVWA_TESTING') == '1'

from vwa.app import i18n
from tools import extract_i18n


def _unique_json_object(pairs):
    keys = [key for key, _value in pairs]
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    assert not duplicates, 'Duplicate JSON keys: ' + ', '.join(duplicates)
    return dict(pairs)


ADDITIONS = json.loads(
    (APP / 'assets/i18n/additions.json').read_text(encoding='utf-8'),
    object_pairs_hook=_unique_json_object,
)
assert set(ADDITIONS) == {'en', 'ja'}
assert set(ADDITIONS['en']) == set(ADDITIONS['ja'])
_FORMAT_PLACEHOLDER = re.compile(r'\{(\d+)(?::[^}]*|![^}]*)?\}')
_PRINTF_PLACEHOLDER = re.compile(r'%(?:\d+\$)?[-+#0]*\d*(?:\.\d+)?[sdgfr]')
_QT_PLACEHOLDER = re.compile(r'%([1-9]\d*)')


def _placeholder_shape(text):
    return (sorted(_FORMAT_PLACEHOLDER.findall(text)),
            sorted(_PRINTF_PLACEHOLDER.findall(text)),
            sorted(_QT_PLACEHOLDER.findall(text)))


for language in ('en', 'ja'):
    for source, target in ADDITIONS[language].items():
        assert isinstance(target, str) and target.strip(), (language, source)
        assert _placeholder_shape(source) == _placeholder_shape(target), (language, source, target)
    merged = i18n.catalog(language)
    for source, target in ADDITIONS[language].items():
        assert merged.get(source) == target, (language, source)
    raw = json.loads((APP / 'assets/i18n' / (language + '.json')).read_text(encoding='utf-8'))
    assert len(raw) >= 1200
    for source, target in raw.items():
        assert isinstance(target, str) and target.strip(), (language, source)
        assert sorted(re.findall(r'\{\d+\}', source)) == sorted(re.findall(r'\{\d+\}', target)), (language, source)
    assert len(i18n.catalog(language)) >= len(raw)

with tempfile.TemporaryDirectory() as temporary:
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
        '}\n', encoding='utf-8')
    strings, _ = extract_i18n.extract_qml_strings(root / 'src')
    assert strings == {'src/quick_ui/Sample.qml': {'试听', '准备 {0}', '选中 %1 首'}}, strings
    dynamic, _ = extract_i18n.extract_qml_strings(root / 'src', include_literals=True)
    assert dynamic['src/quick_ui/Sample.qml'] == {'试听', '准备 {0}', '选中 %1 首', '不要提取', '备用视图'}, dynamic

for language, expected in [('en', 'Verified 2 of 9 files'), ('ja', '検証済みファイル：2 / 9')]:
    i18n.set_language(language)
    assert i18n.tr('已核对 {0} / {1} 个文件', 2, 9) == expected
i18n.set_language('zh-CN')

# Component summaries and state labels enter QML through the catalogue model.
from vwa.app import component_operations
for language in ('en', 'ja'):
    translated = i18n.catalog(language)
    localized = [*component_operations._CATEGORIES.values(), *component_operations._STATUS_TEXT.values(),
                 *(record[2] for record in component_operations._COMPONENTS.values()),
                 '文件缺失', '文件大小不符', 'SHA-256 不符', '无法读取文件']
    assert all(text in translated and translated[text] != text for text in localized), (
        language, [text for text in localized if text not in translated or translated[text] == text])

audit = extract_i18n.audit_i18n(APP)
assert not audit['catalog_errors'], audit['catalog_errors']
assert audit['missing_counts'] == {'en': 0, 'ja': 0}, audit['missing_by_file']
print('PASS: i18n catalogs, numbered placeholders, t/qsTr extraction and zero missing keys')
