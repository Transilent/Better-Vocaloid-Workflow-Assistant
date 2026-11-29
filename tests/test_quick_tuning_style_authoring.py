"""Exercise reference extraction, style authoring and explicit application in Quick."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

import numpy as np
import soundfile as sf
from PySide6.QtCore import QMetaObject, QObject, QUrl
from PySide6.QtGui import QGuiApplication

from vwa.app.common import ROOT, file_hash
from vwa.formats.ustx_tuning import encode
from vwa.tuning.tuning_workflow import read_project
from vwa.ui.quick_app import create_workspace


def score(title):
    return {
        'name': title, 'ustx_version': '0.10', 'resolution': 480,
        'time_signatures': [{'bar_position': 0, 'beat_per_bar': 4, 'beat_unit': 4}],
        'tempos': [{'position': 0, 'bpm': 120}],
        'tracks': [{'track_name': 'Lead'}],
        'voice_parts': [{'track_no': 0, 'position': 0, 'duration': 1920, 'notes': [
            {'position': index * 480, 'duration': 425, 'tone': pitch, 'lyric': lyric}
            for index, (pitch, lyric) in enumerate(((57, '春'), (60, '风'), (59, '微'), (64, '光')))]}],
        'wave_parts': [],
    }


assert os.environ.get('VWA_TESTING') == '1'
app = QGuiApplication([])
engine, window, owner, modes = create_workspace(app, viewport=(1440, 900), scale=100)
tune = owner.tuning
board = tune.styleBoard


def local(path):
    return QUrl.fromLocalFile(str(path))


def wait(label, ready, timeout=15):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        app.processEvents()
        if ready():
            return
        sleep(.01)
    raise AssertionError((label, board.board, tune.studioNotice))


def find(name):
    item = window.findChild(QObject, name)
    if item is None:
        stack = [window.contentItem()]
        while stack:
            node = stack.pop()
            if hasattr(node, 'childItems'):
                if node.objectName() == name:
                    return node
                stack.extend(node.childItems())
    assert item is not None, name
    return item


try:
    with TemporaryDirectory(dir=ROOT / 'work') as directory:
        root = Path(directory)
        source, target, dry = root / 'source.ustx', root / 'target.ustx', root / 'dry.wav'
        source.write_bytes(encode(score('Reference'), b''))
        original = score('Target')
        target.write_bytes(encode(original, b''))
        signal = np.zeros(40000)
        for index, pitch in enumerate((57, 60, 59, 64)):
            samples = np.arange(7083) / 16000
            hz = 440 * 2 ** ((pitch - 69) / 12)
            signal[index * 8000:index * 8000 + len(samples)] = .35 * np.hanning(len(samples)) * np.sin(2 * np.pi * hz * samples)
        sf.write(dry, signal, 16000)
        hashes = file_hash(source), file_hash(target)
        owner.navigate('tuning')
        tune.chooseProject(local(target))
        wait('target loaded', lambda: tune.project is not None and not tune.worker.kind)
        tune.selectSpan(0., 1.6)
        owner.setTuningTab(1)
        assert find('styleWorkshop').isVisible()
        assert all(find('styleFeature_' + key).isVisible() for key in ('onset', 'connection', 'vibrato', 'release'))
        board.addBoardSelection()
        wait('extract current phrase', lambda: len(board.board['sources']) == 1 and not tune.worker.kind)
        # Keep the real WAV alignment and envelope extraction while supplying
        # deterministic pitch frames at the optional pitch-model boundary.
        from vwa.analysis.vocal_analyzer import PitchResult
        def pitch_fixture(path, _cancel, _progress, *, window=None):
            assert Path(path) == dry
            first, last = window or (0., len(signal) / 16000)
            frames = np.arange(first, last, .01)
            midi = np.asarray([57, 60, 59, 64])[np.minimum(3, (frames * 2).astype(int))]
            return PitchResult(.01, midi.astype(float), np.ones(len(midi), dtype=bool))

        with patch('vwa.analysis.vocal_analyzer.infer_pitch', side_effect=pitch_fixture) as model:
            board.addBoardReference(local(source), local(dry))
            wait('aligned dry reference added', lambda: len(board.board['sources']) == 2 and not tune.worker.kind)
            assert model.called
        first, second = board.board['sources']
        board.weightBoardSource(second['id'], .4)
        assert [row['weight'] for row in board.board['sources']] == [1., .4]
        board.setBoardFeature('onset', -38)
        board.setBoardFeature('vibrato', 22)
        board.setBoardFeature('loudness', 6)
        assert board.board['features']['onset'] == -38 and board.board['features']['vibrato'] == 22
        assert set(board.board['features']) >= {'onset', 'connection', 'vibrato', 'release', 'loudness'}
        assert board.board['sources'][0]['id'] == first['id']
        assert not tune.regions
        board.editBoardText('name', '微光风格')
        board.editBoardText('tags', '抒情, 夜色, 抒情')
        button = find('saveAndApplyStyle')
        assert button.property('enabled') and QMetaObject.invokeMethod(button, 'click')
        wait('saved and applied', lambda: len(board.boardLibrary) == 1 and owner.tuningTab == 0)
        style = board.boardLibrary[0]
        identity, version = style['id'], style['version']
        assert tune.studioStyle == identity + '@' + version
        snapshot = board.library.get_snapshot(identity, version)
        assert snapshot['document']['metadata']['tags'] == ['抒情', '夜色']
        assert len(json.loads(snapshot['raw'])['sources']) == 2
        output = root / 'styled.ustx'
        tune.exportStudioProject(local(output))
        wait('styled score written', lambda: output.is_file() and not tune.worker.kind)
        rendered = read_project(output)['voice_parts'][0]
        assert rendered['notes'] == original['voice_parts'][0]['notes']
        assert any(curve['abbr'] == 'pitd' and any(curve['ys']) for curve in rendered['curves'])
        assert (file_hash(source), file_hash(target)) == hashes

        owner.setTuningTab(1)
        board.editBoardStyle(identity, version)
        assert board.board['name'] == '微光风格'
        board.editBoardText('name', '微光风格修订')
        board.saveBoardStyle(False)
        wait('save without applying', lambda: board.boardLibrary[0]['version'] != version and not tune.worker.kind)
        new = board.boardLibrary[0]
        assert new['id'] == identity and tune.studioStyle == identity + '@' + version
        exported = root / 'shared.vwastyle'
        board.exportBoardStyle(identity, new['version'], local(exported))
        wait('export portable style', lambda: exported.is_file() and not tune.worker.kind)
        assert json.loads(exported.read_text(encoding='utf-8-sig'))['format'] == 'vwa.style'
        board.manageBoardStyle('copy', identity, new['version'])
        wait('copy to separate identity', lambda: len(board.boardLibrary) == 2 and not tune.worker.kind)
        copy = next(row for row in board.boardLibrary if row['id'] != identity)
        board.manageBoardStyle('delete', copy['id'], copy['version'])
        wait('delete only the copy', lambda: len(board.boardLibrary) == 1 and not tune.worker.kind)
        assert board.boardLibrary[0]['id'] == identity
        print('PASS Quick style sources, four preview cards, native export and library lifecycle', flush=True)
finally:
    modes.close()
    owner.close()
