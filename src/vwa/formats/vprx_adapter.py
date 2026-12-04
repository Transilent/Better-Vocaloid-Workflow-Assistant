"""VOCALOID7 archive support on top of the existing VOCALOID score geometry."""

import hashlib
import json
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from vwa.app.common import file_hash, native_path
from vwa.app.vwa_io import publish_without_overwrite
from vwa.formats import vpr_adapter as vpr


MAX_FILE_BYTES = vpr.MAX_FILE_BYTES
apply_manual_pitch = vpr.apply_manual_pitch
write_candidate = vpr.write_candidate


class Layout(vpr.Layout):
    format = 'vprx'
    versions = (7,)
    style_only = 'VPRX 支持「保留原表现」下的 DYN 力度和 PIT 音高弯曲。'


def read(source):
    data = vpr.read(source)
    version = data.get('version')
    if not isinstance(version, dict) or type(version.get('major')) is not int or version['major'] != 7:
        raise ValueError('VPRX 需要 VOCALOID7 工程。')
    return data


def process_project(data, options, *, cancel=lambda: None, progress=lambda text: None, layout=None):
    return vpr.process_project(data, options, cancel=cancel, progress=progress, layout=layout or Layout(data))


def selected_indices(data, options, *, layout=None):
    return vpr.selected_indices(data, options, layout=layout or Layout(data))


def extract_wav(source, member_name, destination, source_sha, track, part):
    """Publish a verified companion WAV without interpreting its archive path on disk."""
    if not isinstance(member_name, str) or not member_name:
        raise ValueError('VPRX 伴奏缺少有效的内嵌 WAV。')
    with vpr._archive(source) as archive:
        vpr._members(archive)
        member = archive.NameToInfo.get(f'Project/Audio/{member_name}')
        if member is None or member.is_dir():
            raise ValueError('VPRX 伴奏缺少有效的内嵌 WAV。')
        target = destination / f'vwa-vprx-{source_sha[:20]}-{track + 1}-{part + 1}.wav'
        pending = None
        try:
            with NamedTemporaryFile(dir=native_path(destination), prefix='.vwa-vprx-', delete=False) as output:
                pending = Path(output.name)
                with archive.open(member) as stream:
                    shutil.copyfileobj(stream, output, 1024**2)
            # A retry may reuse identical media published by a previous conversion.
            digest = file_hash(pending)
            if not publish_without_overwrite(pending, target):
                if target.is_symlink() or file_hash(target) != digest:
                    raise ValueError('VPRX 伴奏目标文件已存在且内容不同。')
            return target
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)


class VprxConverter:
    """Use the pinned LibreSVIP VPR renderer and serialize track-owned V7 voice assignments."""

    @staticmethod
    def dump(path, project, options, *, version=7):
        from libresvip.model.base import InstrumentalTrack
        from libresvip.plugins.vpr.options import OutputOptions
        from libresvip.plugins.vpr.vpr_generator import VocaloidGenerator

        generator = VocaloidGenerator(OutputOptions(**options))
        legacy = generator.generate_project(project)
        data = legacy.model_dump(mode='json', exclude_none=True, by_alias=True)
        # Generated tempo events describe the intended timeline. A legacy
        # default 120 BPM global override silently masks them in the editor.
        data['masterTrack']['tempo']['global']['isEnabled'] = False
        if version == 7:
            data.pop('vender', None)
            data['version'] = {'major': 7, 'minor': 0, 'revision': 0}
            data['masterTrack']['isAllAudioEffectsBypassed'] = False
        for track in data['tracks'] if version == 7 else ():
            track['soloState'] = int(track.pop('isSoloMode', False))
            track['isTrackOn'] = True
            track['isAllAudioEffectsBypassed'] = False
            if track['type'] == 1:
                continue
            parts = track['parts']
            voice = parts[0].get('aiVoice' if track['type'] == 2 else 'voice') if parts else None
            if voice is not None:
                track['voice'] = voice
            for part in parts:
                for key in ('aiVoice', 'voice', 'secondaryVoice'):
                    part.pop(key, None)
                for note in part.get('notes', ()):
                    note.pop('isAiVibratoEnabled', None)
        # Reject audio the pinned converter cannot embed, including conflicting basenames.
        sources = [Path(track.audio_file_path).resolve() for track in project.track_list
                   if isinstance(track, InstrumentalTrack)]
        if (len({source.name.casefold() for source in sources}) != len(set(sources))
                or sum(track['type'] == 1 for track in data['tracks']) != len(sources)):
            raise ValueError('VOCALOID 伴奏导出需要可读取的 44.1 kHz、16 位 WAV，且不同文件不得同名。')
        with ZipFile(path, 'w') as archive:
            archive.writestr(vpr.SEQUENCE, json.dumps(data, ensure_ascii=False, allow_nan=False))
            for name, source in generator.wav_paths.items():
                archive.write(source, f'Project/Audio/{name}')
        (read if version == 7 else vpr.read)(path)
        with ZipFile(path) as archive:
            for name, source in generator.wav_paths.items():
                with archive.open(f'Project/Audio/{name}') as audio:
                    if hashlib.file_digest(audio, 'sha256').hexdigest() != file_hash(source):
                        raise ValueError('VOCALOID 内嵌伴奏校验失败，未写出这个文件。')
