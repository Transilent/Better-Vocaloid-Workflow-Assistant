"""Host-ready validation, voicebank binding, and portable packaging for score projects."""
from __future__ import annotations

import copy
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
from uuid import uuid4
import wave
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

from vwa.app.common import file_hash
from vwa.app.vwa_io import atomic_json, publish_without_overwrite
from vwa.formats import project_io
from vwa.state.project_state import read_project, resolve_paths
from vwa.state.song_commands import commit_song_mutation, prepare_mutation
from vwa.state.song_ops_service import _curve_stats, _destination, _request, _source

SUPPORTED_HOSTS = frozenset({'svp', 'vsqx', 'ustx', 'acep', 'vpr', 'vprx'})
DEFAULT_PLACEHOLDERS = {
    'vsqx': frozenset({'Tianyi_CHN', 'CYBER_DIVA', 'VY1V4'}),
    'vpr': frozenset({'Luo_Tianyi_Wan'}),
    'vprx': frozenset({'Luo_Tianyi_Wan'}),
}
SILENT_RMS_DB = -50.0
DEFAULT_DENSE_THRESHOLD = 16.0


def _audio_probe(path: Path) -> tuple[bool | None, float | None]:
    """Return (is_silent, duration_s) for a WAV/audio file using lightweight readers."""
    if not path.is_file():
        return None, None
    try:
        import numpy as np
        try:
            import soundfile as sf
            info = sf.info(str(path))
            duration = float(info.frames / info.samplerate) if info.samplerate else None
            # Sample up to 300s in bounded chunks to compute RMS without huge RAM spikes.
            sum_sq = 0.0
            total = 0
            max_abs = 0.0
            with sf.SoundFile(str(path), 'r') as handle:
                while True:
                    block = handle.read(65536, dtype='float32', always_2d=False)
                    if block.size == 0:
                        break
                    arr = np.asarray(block, dtype=np.float32)
                    peak = float(np.max(np.abs(arr)))
                    if peak > max_abs:
                        max_abs = peak
                    sum_sq += float(np.sum(arr * arr, dtype=np.float64))
                    total += arr.size
            if total == 0:
                return True, duration
            rms = math.sqrt(sum_sq / total)
            rms_db = 20.0 * math.log10(max(rms, 1e-12))
            return bool(rms_db < SILENT_RMS_DB and max_abs < 0.01), duration
        except ImportError:
            pass
    except ImportError:
        pass
    # Pure stdlib wave fallback for lightweight environments without numpy/soundfile.
    try:
        with wave.open(str(path), 'rb') as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            width = wf.getsampwidth()
            duration = float(frames / rate) if rate else None
            if frames == 0 or width not in (1, 2, 4):
                return True, duration
            raw = wf.readframes(min(frames, rate * 60))
            if not raw:
                return True, duration
            step = width
            denom = float(1 << (8 * width - 1)) if width > 1 else 128.0
            sum_sq = 0.0
            count = 0
            max_abs = 0.0
            for idx in range(0, len(raw) - step + 1, step):
                sample = int.from_bytes(raw[idx:idx + step], 'little', signed=(width > 1))
                if width == 1:
                    sample -= 128
                val = sample / denom
                aval = abs(val)
                if aval > max_abs:
                    max_abs = aval
                sum_sq += val * val
                count += 1
            if count == 0:
                return True, duration
            rms_db = 20.0 * math.log10(max(math.sqrt(sum_sq / count), 1e-12))
            return bool(rms_db < SILENT_RMS_DB and max_abs < 0.01), duration
    except (wave.Error, OSError, EOFError):
        return None, None


def _is_abs_ref(ref: str) -> bool:
    if not ref:
        return False
    return Path(ref).is_absolute() or bool(re.match(r'^[A-Za-z]:[\\/]', ref))


def _resolve_audio_ref(ref: str, project_path: Path, fmt: str) -> Path:
    if _is_abs_ref(ref):
        return Path(ref)
    if fmt == 'vsqx':
        wavparts = project_path.parent / f'{project_path.stem}.wavparts' / ref
        if wavparts.is_file():
            return wavparts
    return (project_path.parent / ref).resolve()


def _rel_ref(target_file: Path, base_dir: Path, *, posix: bool = True) -> tuple[str, bool]:
    """Compute a portable relative reference if on the same drive; else return absolute."""
    try:
        rel = os.path.relpath(str(target_file.resolve()), str(base_dir.resolve()))
        if posix:
            rel = rel.replace('\\', '/')
        return rel, False
    except ValueError:
        return str(target_file.resolve()), True


def _pick_voicebank(voicebank_name: Any, track_index: int, track_name: str) -> str | None:
    if voicebank_name is None:
        return None
    if isinstance(voicebank_name, str):
        clean = voicebank_name.strip()
        return clean or None
    if isinstance(voicebank_name, dict):
        for key in (track_index, str(track_index), track_name):
            if key in voicebank_name and isinstance(voicebank_name[key], str):
                clean = voicebank_name[key].strip()
                if clean:
                    return clean
        return None
    raise ValueError('voicebank_name 必须是声库名称字符串或按轨映射的字典。')


def _vsqx_voice_names(xml_text: str) -> list[str]:
    root = ET.fromstring(xml_text)
    vt = root.find('./{*}vVoiceTable')
    if vt is None:
        return []
    names = []
    for voice in vt:
        node = voice.find('./{*}name')
        if node is None:
            node = voice.find('./{*}vVoiceName')
        names.append((node.text or '').strip() if node is not None else '')
    return names


def _vsqx_patch_voicebanks(xml_text: str, voicebank_name: Any) -> str:
    vt_match = re.search(r'(<vVoiceTable\b[^>]*>)(.*?)(</vVoiceTable>)', xml_text, flags=re.DOTALL)
    if not vt_match:
        return xml_text
    body = vt_match.group(2)
    tag = 'vVoiceName' if '<vVoiceName>' in body else 'name'
    idx = 0

    def _replace_voice(match: re.Match) -> str:
        nonlocal idx
        current = match.group(2).strip()
        chosen = _pick_voicebank(voicebank_name, idx, current or f'vVoice[{idx}]')
        idx += 1
        if not chosen:
            return match.group(0)
        escaped = xml_escape(chosen)
        return f'{match.group(1)}{escaped}{match.group(3)}'

    patched = re.sub(rf'(<{tag}>)(.*?)(</{tag}>)', _replace_voice, body, flags=re.DOTALL)
    return xml_text[:vt_match.start(2)] + patched + xml_text[vt_match.end(2):]


def _vsqx_audio_refs(xml_text: str) -> list[tuple[str, str]]:
    root = ET.fromstring(xml_text)
    refs = []
    for tag in ('monoTrack', 'stTrack'):
        for track in root.findall(f'./{{*}}{tag}'):
            for wp in track.findall('./{*}wavPart'):
                fp = wp.find('./{*}filePath')
                if fp is not None and (fp.text or '').strip():
                    refs.append((tag, (fp.text or '').strip()))
    return refs


def _vsqx_patch_audio_ref(xml_text: str, new_filename: str | None, *, target_index: int = 0) -> str:
    """Replace or remove the target_index-th wavPart with a filePath in stTrack/monoTrack."""
    seen = 0

    def _replace_part(match: re.Match) -> str:
        nonlocal seen
        block = match.group(0)
        if '<filePath>' not in block:
            return block
        current_idx = seen
        seen += 1
        if current_idx != target_index:
            return block
        if new_filename is None:
            return ''
        escaped = xml_escape(new_filename)
        return re.sub(
            r'(<filePath>)(.*?)(</filePath>)',
            lambda m: f'{m.group(1)}{escaped}{m.group(3)}',
            block,
            count=1,
            flags=re.DOTALL,
        )

    return re.sub(r'<wavPart\b[^>]*>.*?</wavPart>', _replace_part, xml_text, flags=re.DOTALL)


def _ustx_audio_track_indices(data: dict) -> set[int]:
    return {int(p.get('track_no')) for p in (data.get('wave_parts') or [])
            if isinstance(p, dict) and isinstance(p.get('track_no'), int)}


def _inspect_and_patch_host(
    data: dict,
    fmt: str,
    *,
    source_path: Path,
    dest_path: Path,
    voicebank_name: Any,
    backing_audio: Path | None,
    package_dir: Path | None,
    strip_silent_audio: bool,
    strip_empty_vocal_tracks: bool,
    dry_run: bool,
) -> dict[str, Any]:
    """Inspect (and when not dry_run, patch) voicebank bindings and audio references."""
    mutated = copy.deepcopy(data)
    missing_bindings: list[dict[str, Any]] = []
    broken_audio_refs: list[dict[str, Any]] = []
    stripped_tracks: list[dict[str, Any]] = []
    packaged_audio_copies: list[tuple[Path, Path]] = []
    voicebanks: list[dict[str, Any]] = []
    explicit_confirmed = voicebank_name is not None
    placeholders = DEFAULT_PLACEHOLDERS.get(fmt, frozenset())

    def stage_audio_copy(src_audio: Path) -> tuple[str, bool, Path]:
        """Determine target path & relative ref for an audio asset."""
        if package_dir is not None:
            if fmt == 'vsqx':
                wav_dir = package_dir / f'{dest_path.stem}.wavparts'
                target = wav_dir / src_audio.name
                if not dry_run:
                    packaged_audio_copies.append((src_audio, target))
                return src_audio.name, False, target
            audio_dir = package_dir / 'audio'
            target = audio_dir / src_audio.name
            if not dry_run:
                packaged_audio_copies.append((src_audio, target))
            rel = f'audio/{src_audio.name}'
            return rel, False, target
        if fmt == 'vsqx':
            wav_dir = dest_path.parent / f'{dest_path.stem}.wavparts'
            target = wav_dir / src_audio.name
            if not dry_run:
                packaged_audio_copies.append((src_audio, target))
            return src_audio.name, False, target
        rel, is_abs = _rel_ref(src_audio, dest_path.parent, posix=(fmt != 'acep'))
        return rel, is_abs, src_audio

    def check_audio_entry(track_index: int, track_name: str, ref: str, *, resolved_override: Path | None = None):
        if not ref:
            return
        if _is_abs_ref(ref):
            broken_audio_refs.append({
                'track_index': track_index, 'track_name': track_name, 'reference': ref,
                'reason': 'absolute_path',
                'hint': 'Pass package_dir or backing_audio inside the project directory to rewrite as a relative path.',
            })
        resolved = resolved_override or _resolve_audio_ref(ref, dest_path if not dry_run else source_path, fmt)
        if not resolved.is_file():
            broken_audio_refs.append({
                'track_index': track_index, 'track_name': track_name, 'reference': ref,
                'reason': 'missing_file',
                'hint': 'Provide a valid backing_audio file or package_dir so the host can resolve the audio track.',
            })
            return
        silent, _ = _audio_probe(resolved)
        if silent is True:
            broken_audio_refs.append({
                'track_index': track_index, 'track_name': track_name, 'reference': ref,
                'reason': 'silent_audio',
                'hint': 'Replace with real instrumental audio via backing_audio or enable strip_silent_audio.',
            })

    # --- Format-specific voicebank + audio inspection/patching ---
    if fmt == 'svp':
        tracks = mutated.get('tracks') or []
        kept_tracks = []
        has_inst = False
        for i, track in enumerate(tracks):
            if not isinstance(track, dict):
                kept_tracks.append(track)
                continue
            name = str(track.get('name') or f'Track {i}')
            mr = track.get('mainRef') if isinstance(track.get('mainRef'), dict) else {}
            is_inst = bool(mr.get('isInstrumental'))
            if is_inst:
                has_inst = True
                audio = mr.get('audio') if isinstance(mr.get('audio'), dict) else {}
                ref = str(audio.get('filename') or '')
                if backing_audio is not None:
                    rel, _, planned = stage_audio_copy(backing_audio)
                    _, dur = _audio_probe(backing_audio)
                    audio['filename'] = rel
                    if dur is not None:
                        audio['duration'] = round(dur, 3)
                    mr['audio'] = audio
                    kept_tracks.append(track)
                    check_audio_entry(i, name, rel, resolved_override=backing_audio)
                else:
                    resolved = _resolve_audio_ref(ref, source_path, fmt) if ref else None
                    silent = _audio_probe(resolved)[0] if (resolved and resolved.is_file()) else None
                    if strip_silent_audio and not dry_run and silent is True:
                        stripped_tracks.append({'track_index': i, 'name': name, 'reason': 'silent_instrumental'})
                        continue
                    if package_dir is not None and resolved and resolved.is_file():
                        rel, _, _ = stage_audio_copy(resolved)
                        audio['filename'] = rel
                        mr['audio'] = audio
                        ref = rel
                    kept_tracks.append(track)
                    check_audio_entry(i, name, ref, resolved_override=resolved if (resolved and resolved.is_file()) else None)
            else:
                notes = (track.get('mainGroup') or {}).get('notes') if isinstance(track.get('mainGroup'), dict) else []
                if strip_empty_vocal_tracks and not dry_run and not notes and not track.get('groups'):
                    stripped_tracks.append({'track_index': i, 'name': name, 'reason': 'empty_vocal_track'})
                    continue
                db = mr.get('database') if isinstance(mr.get('database'), dict) else {}
                chosen = _pick_voicebank(voicebank_name, i, name)
                if chosen:
                    db['name'] = chosen
                    mr['database'] = db
                    track['mainRef'] = mr
                current_vb = str(db.get('name') or '').strip()
                voicebanks.append({'track_index': i, 'track_name': name, 'voicebank': current_vb})
                if not current_vb:
                    missing_bindings.append({
                        'track_index': i, 'track_name': name, 'current_voicebank': '',
                        'reason': 'unbound',
                        'hint': 'Pass voicebank_name (e.g. "Asterian" or "诗岸") to bind a SynthV voicebank.',
                    })
                kept_tracks.append(track)
        if backing_audio is not None and not has_inst:
            rel, _, _ = stage_audio_copy(backing_audio)
            _, dur = _audio_probe(backing_audio)
            kept_tracks.append({
                'name': 'Instrumental',
                'dispColor': 'ff478a6a',
                'dispOrder': len(kept_tracks),
                'renderEnabled': False,
                'mixer': {'gainDecibel': 0.0, 'pan': 0.0, 'mute': False, 'solo': False, 'display': True},
                'mainGroup': {'name': 'main', 'uuid': str(uuid4()), 'parameters': {}, 'notes': []},
                'mainRef': {
                    'groupID': '', 'blickOffset': 0, 'pitchOffset': 0, 'isInstrumental': True,
                    'audio': {'filename': rel, 'duration': round(dur, 3) if dur is not None else 0.0},
                    'database': {'name': '', 'language': '', 'phoneset': '', 'backendType': ''},
                },
                'groups': [],
            })
            check_audio_entry(len(kept_tracks) - 1, 'Instrumental', rel, resolved_override=backing_audio)
        mutated['tracks'] = kept_tracks

    elif fmt == 'ustx':
        tracks = mutated.get('tracks') or []
        wave_parts = list(mutated.get('wave_parts') or [])
        audio_track_nos = _ustx_audio_track_indices(mutated)
        for i, track in enumerate(tracks):
            if not isinstance(track, dict) or i in audio_track_nos:
                continue
            name = str(track.get('track_name') or f'Track {i}')
            chosen = _pick_voicebank(voicebank_name, i, name)
            if chosen:
                track['singer'] = chosen
            current_vb = str(track.get('singer') or '').strip()
            voicebanks.append({'track_index': i, 'track_name': name, 'voicebank': current_vb})
            if not current_vb:
                missing_bindings.append({
                    'track_index': i, 'track_name': name, 'current_voicebank': '',
                    'reason': 'unbound',
                    'hint': 'Pass voicebank_name to bind an OpenUtau singer.',
                })
        kept_waves = []
        for idx, wp in enumerate(wave_parts):
            if not isinstance(wp, dict):
                continue
            ref = str(wp.get('relative_path') or '')
            wname = str(wp.get('name') or f'Wave {idx}')
            tno = int(wp.get('track_no', idx))
            if backing_audio is not None:
                rel, _, _ = stage_audio_copy(backing_audio)
                _, dur = _audio_probe(backing_audio)
                wp['relative_path'] = rel
                if dur is not None:
                    wp['file_duration_ms'] = round(dur * 1000.0, 1)
                kept_waves.append(wp)
                check_audio_entry(tno, wname, rel, resolved_override=backing_audio)
            else:
                resolved = _resolve_audio_ref(ref, source_path, fmt) if ref else None
                silent = _audio_probe(resolved)[0] if (resolved and resolved.is_file()) else None
                if strip_silent_audio and not dry_run and silent is True:
                    stripped_tracks.append({'track_index': tno, 'name': wname, 'reason': 'silent_instrumental'})
                    continue
                if package_dir is not None and resolved and resolved.is_file():
                    rel, _, _ = stage_audio_copy(resolved)
                    wp['relative_path'] = rel
                    ref = rel
                kept_waves.append(wp)
                check_audio_entry(tno, wname, ref, resolved_override=resolved if (resolved and resolved.is_file()) else None)
        if backing_audio is not None and not wave_parts:
            rel, _, _ = stage_audio_copy(backing_audio)
            _, dur = _audio_probe(backing_audio)
            new_no = len(tracks)
            tracks.append({'singer': '', 'phonemizer': '', 'track_name': 'Instrumental', 'track_color': 'Blue',
                           'mute': False, 'solo': False, 'volume': 0.0, 'pan': 0.0})
            kept_waves.append({
                'name': 'Instrumental', 'position': 0, 'track_no': new_no, 'comment': '',
                'relative_path': rel, 'file_duration_ms': round(dur * 1000.0, 1) if dur is not None else 0.0,
                'skip_ms': 0, 'trim_ms': 0,
            })
            check_audio_entry(new_no, 'Instrumental', rel, resolved_override=backing_audio)
        mutated['wave_parts'] = kept_waves

    elif fmt == 'vsqx':
        xml_text = mutated['xml']
        if voicebank_name is not None:
            xml_text = _vsqx_patch_voicebanks(xml_text, voicebank_name)
        names = _vsqx_voice_names(xml_text)
        if not names:
            missing_bindings.append({
                'track_index': 0, 'track_name': 'vVoiceTable', 'current_voicebank': '',
                'reason': 'unbound',
                'hint': 'VSQX has no voicebank entry in vVoiceTable.',
            })
        for i, vb in enumerate(names):
            voicebanks.append({'track_index': i, 'track_name': f'vVoice[{i}]', 'voicebank': vb})
            if not vb:
                missing_bindings.append({
                    'track_index': i, 'track_name': f'vVoice[{i}]', 'current_voicebank': '',
                    'reason': 'unbound',
                    'hint': 'Pass voicebank_name to bind a VOCALOID voicebank.',
                })
            elif vb in placeholders and not explicit_confirmed:
                missing_bindings.append({
                    'track_index': i, 'track_name': f'vVoice[{i}]', 'current_voicebank': vb,
                    'reason': 'default_placeholder',
                    'hint': f'VSQX uses auto-filled placeholder "{vb}". Pass voicebank_name explicitly to confirm or replace it.',
                })
        audio_refs = _vsqx_audio_refs(xml_text)
        if backing_audio is not None and not audio_refs:
            broken_audio_refs.append({
                'track_index': 0, 'track_name': 'stTrack', 'reference': str(backing_audio.name),
                'reason': 'no_wavpart_slot',
                'hint': 'VSQX has no existing <wavPart> slot to bind backing_audio; export with instrumental audio or attach in VOCALOID.',
            })
        live_idx = 0
        for idx, (tag, ref) in enumerate(audio_refs):
            if backing_audio is not None:
                rel, _, _ = stage_audio_copy(backing_audio)
                xml_text = _vsqx_patch_audio_ref(xml_text, rel, target_index=live_idx)
                live_idx += 1
                check_audio_entry(idx, tag, rel, resolved_override=backing_audio)
            else:
                resolved = _resolve_audio_ref(ref, source_path, fmt)
                silent = _audio_probe(resolved)[0] if resolved.is_file() else None
                if strip_silent_audio and not dry_run and silent is True:
                    xml_text = _vsqx_patch_audio_ref(xml_text, None, target_index=live_idx)
                    stripped_tracks.append({'track_index': idx, 'name': tag, 'reason': 'silent_instrumental'})
                    continue
                if package_dir is not None and resolved.is_file():
                    rel, _, _ = stage_audio_copy(resolved)
                    xml_text = _vsqx_patch_audio_ref(xml_text, rel, target_index=live_idx)
                    ref = rel
                live_idx += 1
                check_audio_entry(idx, tag, ref, resolved_override=resolved if resolved.is_file() else None)
        mutated['xml'] = xml_text

    elif fmt in ('vpr', 'vprx'):
        voices = mutated.get('voices') or []
        if voicebank_name is not None and voices:
            for i, row in enumerate(voices):
                if isinstance(row, dict):
                    current_name = str(row.get('name') or '').strip()
                    chosen = _pick_voicebank(voicebank_name, i, current_name or f'voice[{i}]')
                    if chosen:
                        row['name'] = chosen
        if not voices:
            missing_bindings.append({
                'track_index': 0, 'track_name': 'voices', 'current_voicebank': '',
                'reason': 'unbound', 'hint': 'VPR project has no voicebank entry.',
            })
        for i, row in enumerate(voices):
            vb = str(row.get('name') or '').strip() if isinstance(row, dict) else ''
            voicebanks.append({'track_index': i, 'track_name': f'voice[{i}]', 'voicebank': vb})
            if not vb:
                missing_bindings.append({
                    'track_index': i, 'track_name': f'voice[{i}]', 'current_voicebank': '',
                    'reason': 'unbound', 'hint': 'Pass voicebank_name to bind a VOCALOID voicebank.',
                })
            elif vb in placeholders and not explicit_confirmed:
                missing_bindings.append({
                    'track_index': i, 'track_name': f'voice[{i}]', 'current_voicebank': vb,
                    'reason': 'default_placeholder',
                    'hint': f'VPR uses auto-filled placeholder "{vb}". Pass voicebank_name explicitly to confirm or replace it.',
                })
        if backing_audio is not None:
            broken_audio_refs.append({
                'track_index': 0, 'track_name': 'Audio', 'reference': str(backing_audio.name),
                'reason': 'no_audio_track_slot',
                'hint': f'{fmt.upper()} embeds audio tracks inside its archive; import backing_audio directly inside VOCALOID.',
            })

    elif fmt == 'acep':
        proj = mutated.get('project') if isinstance(mutated.get('project'), dict) else mutated
        tracks = proj.get('tracks') or []
        kept_tracks = []
        has_audio_pattern = False
        for i, track in enumerate(tracks):
            if not isinstance(track, dict):
                kept_tracks.append(track)
                continue
            ttype = str(track.get('type') or '')
            name = str(track.get('name') or f'Track {i}')
            if ttype == 'audio':
                patterns = track.get('patterns') or []
                kept_pats = []
                for pat in patterns:
                    if not isinstance(pat, dict):
                        continue
                    has_audio_pattern = True
                    ref = str(pat.get('path') or '')
                    if backing_audio is not None:
                        rel, _, _ = stage_audio_copy(backing_audio)
                        pat['path'] = rel
                        kept_pats.append(pat)
                        check_audio_entry(i, name, rel, resolved_override=backing_audio)
                    else:
                        resolved = _resolve_audio_ref(ref, source_path, fmt) if ref else None
                        silent = _audio_probe(resolved)[0] if (resolved and resolved.is_file()) else None
                        if strip_silent_audio and not dry_run and silent is True:
                            stripped_tracks.append({'track_index': i, 'name': name, 'reason': 'silent_instrumental'})
                            continue
                        if package_dir is not None and resolved and resolved.is_file():
                            rel, _, _ = stage_audio_copy(resolved)
                            pat['path'] = rel
                            ref = rel
                        kept_pats.append(pat)
                        check_audio_entry(i, name, ref, resolved_override=resolved if (resolved and resolved.is_file()) else None)
                if kept_pats or not patterns:
                    track['patterns'] = kept_pats
                    kept_tracks.append(track)
            else:
                singer = track.get('singer')
                chosen = _pick_voicebank(voicebank_name, i, name)
                if chosen:
                    if isinstance(singer, dict):
                        singer['name'] = chosen
                    else:
                        track['singer'] = {'name': chosen}
                    singer = track['singer']
                vb = str(singer.get('name') or '').strip() if isinstance(singer, dict) else (str(singer).strip() if isinstance(singer, str) else '')
                voicebanks.append({'track_index': i, 'track_name': name, 'voicebank': vb})
                if not vb:
                    missing_bindings.append({
                        'track_index': i, 'track_name': name, 'current_voicebank': '',
                        'reason': 'unbound', 'hint': 'Pass voicebank_name to bind an ACE Studio singer.',
                    })
                kept_tracks.append(track)
        if backing_audio is not None and not has_audio_pattern:
            broken_audio_refs.append({
                'track_index': 0, 'track_name': 'Audio', 'reference': str(backing_audio.name),
                'reason': 'no_audio_track_slot',
                'hint': 'ACEP project has no existing audio track pattern to bind backing_audio; import audio in ACE Studio.',
            })
        proj['tracks'] = kept_tracks

    return {
        'mutated': mutated,
        'voicebanks': voicebanks,
        'missing_bindings': missing_bindings,
        'broken_audio_refs': broken_audio_refs,
        'stripped_tracks': stripped_tracks,
        'packaged_audio_copies': packaged_audio_copies,
    }


def _collect_resolved_review_ids(job: Path, doc: dict | None = None) -> set[str]:
    """Gather review item IDs resolved in tuning drafts or project metadata."""
    import json
    resolved: set[str] = set()
    if isinstance(doc, dict):
        tuning_meta = doc.get('tuning')
        if isinstance(tuning_meta, dict):
            for key in ('resolved_review_ids', 'review_resolved'):
                vals = tuning_meta.get(key)
                if isinstance(vals, (list, tuple, set)):
                    resolved.update(str(v) for v in vals if v)
    tuning_dir = Path(job) / 'tuning'
    if tuning_dir.is_dir():
        for draft_file in tuning_dir.glob('*.json'):
            try:
                data = json.loads(draft_file.read_text(encoding='utf-8-sig'))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            for key in ('review_resolved', 'resolved_review_ids', 'resolved_reviews'):
                vals = data.get(key)
                if isinstance(vals, (list, tuple, set)):
                    resolved.update(str(v) for v in vals if v)
    return resolved


def _track_voice_role(track: Any, index: int) -> str:
    name = str(getattr(track, 'name', '') or '').casefold()
    if any(tok in name for tok in ('backing', 'harmony', '和声', 'コーラス')):
        return 'backing'
    if any(tok in name for tok in ('lead', '主唱', 'メイン')):
        return 'lead'
    if any(tok in name for tok in ('vocals', '人声')):
        return 'vocals'
    return 'lead' if index == 0 else 'backing'


def _review_item_remediated_in_score(
    item: dict[str, Any],
    score_notes: list[tuple[str, float, float, int]],
) -> bool:
    """Return True when a static transcription review item has visibly been fixed in the live score."""
    start = item.get('start')
    if not isinstance(start, (int, float)) or not score_notes:
        return False
    kind = str(item.get('category') or item.get('kind') or item.get('reason') or '').strip().lower()
    voice = str(item.get('voice') or '').strip().casefold()
    scoped = [n for n in score_notes if n[0] == voice] if voice else []
    pool = scoped if scoped else score_notes
    nearby = [n for n in pool if abs(n[1] - float(start)) <= 0.12]
    if kind in ('ghost_note', 'short_ornament'):
        return not any(dur < 0.12 for _, _, dur, _ in nearby)
    orig_pitch = item.get('note_pitch')
    if orig_pitch is None:
        orig_pitch = item.get('pitch')
    if isinstance(orig_pitch, (int, float)) and kind in ('octave_or_pitch', 'score_anomaly', 'mild_pitch_offset', 'pitch'):
        return not any(abs(p - int(round(orig_pitch))) == 0 for _, _, _, p in nearby)
    return False


def _load_high_reviews(job: Path, *, score=None, doc: dict | None = None) -> list[dict[str, Any]]:
    import json
    resolved_ids = _collect_resolved_review_ids(Path(job), doc)
    score_notes: list[tuple[str, float, float, int]] = []
    if score is not None:
        clock = getattr(score, 'clock', None)
        for idx, track in enumerate(getattr(score, 'tracks', ())):
            role = _track_voice_role(track, idx)
            for n in getattr(track, 'notes', ()):
                if hasattr(n, 'start_sec') and hasattr(n, 'end_sec') and n.pitch is not None:
                    start_s = float(n.start_sec)
                    end_s = float(n.end_sec)
                    score_notes.append((role, start_s, max(0.0, end_s - start_s), int(round(n.pitch))))
                elif clock is not None and hasattr(n, 'start') and hasattr(n, 'end') and n.pitch is not None:
                    start_s = float(clock.to_seconds(n.start))
                    end_s = float(clock.to_seconds(n.end))
                    score_notes.append((role, start_s, max(0.0, end_s - start_s), int(round(n.pitch))))
    found: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for rel in ('exports/report.json', 'midi/report.json'):
        report_path = Path(job) / rel
        if not report_path.is_file():
            continue
        try:
            data = json.loads(report_path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            continue
        raw = data.get('review_items')
        if not isinstance(raw, list):
            continue
        for item in raw:
            if not (isinstance(item, dict) and not item.get('resolved')
                    and str(item.get('severity') or '').strip().lower() in ('high', 'error', 'critical')):
                continue
            item_id = str(item.get('id') or '')
            if item_id and item_id in resolved_ids:
                continue
            if score_notes and _review_item_remediated_in_score(item, score_notes):
                continue
            key = (item.get('id'), item.get('start'), item.get('reason'))
            if key not in seen:
                seen.add(key)
                found.append(item)
    return found


def finalize_host_project(
    job,
    *,
    source=None,
    target_host=None,
    voicebank_name=None,
    backing_audio=None,
    package_dir=None,
    output=None,
    strip_silent_audio=True,
    strip_empty_vocal_tracks=False,
    max_pts_per_note=DEFAULT_DENSE_THRESHOLD,
    dry_run=False,
    actor='agent',
    if_revision=None,
    command_id=None,
    note='',
    _asset=Path,
):
    """Validate host readiness, optionally bind voicebank/audio, and package a portable host handoff."""
    payload = _request(locals())
    if type(dry_run) is not bool:
        raise ValueError('dry_run 必须是布尔值。')
    if not isinstance(max_pts_per_note, (int, float)) or max_pts_per_note <= 0:
        raise ValueError('max_pts_per_note 必须为正数。')

    if not dry_run:
        doc, replay = prepare_mutation(job, actor, command_id, if_revision,
                                       action='finalize_host_project', request_payload=payload)
        if replay:
            return replay
    else:
        doc = read_project(job)
    doc = resolve_paths(job, doc)
    snap = _source(job, doc, source, _asset)

    host = str(target_host).strip().lower().lstrip('.') if target_host else snap.format
    if host not in SUPPORTED_HOSTS:
        raise ValueError(f'target_host 仅支持 {", ".join(sorted(SUPPORTED_HOSTS))}。')

    backing_path = Path(_asset(backing_audio)) if backing_audio else None
    if backing_path is not None and not backing_path.is_file():
        raise ValueError(f'找不到指定的伴奏音频：{backing_audio}')

    pkg_dir = Path(_asset(package_dir)) if package_dir else None
    if pkg_dir is not None and pkg_dir.exists() and not pkg_dir.is_dir():
        raise ValueError('package_dir 必须是目录路径。')

    working_snap = snap
    temp_conv_dir = None
    try:
        if host != snap.format:
            from vwa.state import mcp_runtime_tier
            mcp_runtime_tier.require(mcp_runtime_tier.detect_runtime_tier(), 'convert_score_project')
            from vwa.formats.project_convert_service import convert_project_file
            temp_conv_dir = tempfile.TemporaryDirectory(prefix='vwa-finalize-', ignore_cleanup_errors=True)
            conv = convert_project_file(snap.path, host, Path(temp_conv_dir.name))
            conv_path = None
            if isinstance(conv, dict):
                if conv.get('output'):
                    conv_path = Path(conv['output'])
                elif isinstance(conv.get('outputs'), list) and conv['outputs']:
                    first = conv['outputs'][0]
                    if isinstance(first, dict) and first.get('path'):
                        conv_path = Path(first['path'])
            if conv_path is None or not conv_path.is_file():
                raise RuntimeError(f'无法将工程转换为目标宿主格式 {host}。')
            working_snap = project_io.read_source(conv_path)

        # Compute output destination.
        if pkg_dir is not None:
            dest_name = Path(output).name if output else f'{snap.path.stem}-final.{host}'
            if not dest_name.lower().endswith(f'.{host}'):
                dest_name = f'{Path(dest_name).stem}.{host}'
            dest_path = pkg_dir / dest_name
            staged_path = pkg_dir / f'.vwa-final-{uuid4().hex}.{host}'
        else:
            dest_path, staged_path = _destination(job, 'exports', f'{snap.path.stem}-final', f'.{host}', output)

        # Evaluate score notes & curve density on the working snapshot.
        score = working_snap.score
        ir = score.to_editable_score()
        curve_density: list[dict[str, Any]] = []
        total_vocal_notes = 0
        warnings: list[dict[str, Any]] = []
        for i, track in enumerate(score.tracks):
            n_count = len(track.notes)
            total_vocal_notes += n_count
            if n_count == 0:
                warnings.append({
                    'code': 'EMPTY_VOCAL_TRACK',
                    'track_index': i,
                    'track_name': track.name,
                    'message': f'轨道 {track.name or i} 没有音符。',
                })
            placements = ir.tracks[i].placements
            for row in _curve_stats(score, i, placements, n_count):
                dense = bool(row['pts_per_note'] > float(max_pts_per_note))
                curve_density.append({
                    'track_index': i,
                    'parameter': row['parameter'],
                    'points': row['point_count'],
                    'pts_per_note': row['pts_per_note'],
                    'median_dt_ms': row['median_dt_ms'],
                    'dense_warning': dense,
                })
        curve_density_ok = not any(row['dense_warning'] for row in curve_density)

        host_check = _inspect_and_patch_host(
            working_snap.data, host,
            source_path=snap.path,
            dest_path=dest_path,
            voicebank_name=voicebank_name,
            backing_audio=backing_path,
            package_dir=pkg_dir,
            strip_silent_audio=bool(strip_silent_audio),
            strip_empty_vocal_tracks=bool(strip_empty_vocal_tracks),
            dry_run=dry_run,
        )

        high_reviews = _load_high_reviews(Path(job), score=score, doc=doc)
        unresolved_high_reviews = len(high_reviews)

        blockers: list[dict[str, Any]] = []
        if total_vocal_notes == 0:
            blockers.append({'code': 'EMPTY_SCORE', 'message': '工程中没有任何演唱音符。'})
        for item in host_check['missing_bindings']:
            warnings.append({
                'code': 'MISSING_VOICEBANK_BINDING',
                'track_index': item['track_index'],
                'reason': item['reason'],
                'message': f"轨道 {item['track_name']} 未确认声库绑定（{item['reason']}）。",
                'hint': item['hint'],
            })
        for item in host_check['broken_audio_refs']:
            blockers.append({
                'code': 'BROKEN_AUDIO_REF',
                'track_index': item['track_index'],
                'path': item['reference'],
                'reason': item['reason'],
                'message': f"音频引用异常（{item['reason']}）：{item['reference']}",
                'hint': item['hint'],
            })
        if not curve_density_ok:
            dense_lanes = [f"t{r['track_index']}:{r['parameter']}({r['pts_per_note']} pts/note)"
                           for r in curve_density if r['dense_warning']]
            warnings.append({
                'code': 'DENSE_CURVES',
                'message': f'以下曲线密度超过 {max_pts_per_note} 点/音符：{", ".join(dense_lanes)}',
                'hint': '建议执行 edit_curves(decimate_curve) 或以 expression_density="editable" 简化曲线。',
            })
        if unresolved_high_reviews > 0:
            blockers.append({
                'code': 'UNRESOLVED_HIGH_REVIEWS',
                'count': unresolved_high_reviews,
                'message': f'尚有 {unresolved_high_reviews} 处高严重度待核对项未处理。',
                'hint': '建议先调用 audit_score 或核对清单处理高风险问题后再交付。',
            })

        host_ready = len(blockers) == 0
        summary = {
            'host_ready': host_ready,
            'target_host': host,
            'source': str(snap.path),
            'source_format': snap.format,
            'total_vocal_notes': total_vocal_notes,
            'voicebanks': host_check['voicebanks'],
            'missing_bindings': host_check['missing_bindings'],
            'broken_audio_refs': host_check['broken_audio_refs'],
            'stripped_tracks': host_check['stripped_tracks'],
            'unresolved_high_reviews': unresolved_high_reviews,
            'curve_density_ok': curve_density_ok,
            'curve_density': curve_density,
            'blockers': blockers,
            'warnings': warnings,
            'dry_run': dry_run,
        }
        if dry_run:
            return {**summary, 'song_revision': doc.get('song_revision', 0)}

        if dest_path.exists() or dest_path.is_symlink():
            raise FileExistsError(dest_path)
        manifest_path = dest_path.with_suffix('.host_manifest.json')
        if manifest_path.exists() or manifest_path.is_symlink():
            raise FileExistsError(manifest_path)

        from vwa.tuning.tuning_workflow import export_processed_project

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        staged_manifest = manifest_path.with_name(f'.vwa-manifest-{uuid4().hex}.json')
        packaged_files: list[str] = []
        created_audio: list[Path] = []
        published = False
        published_dest = False
        published_manifest = False
        try:
            # Copy packaged audio files first so any downstream verification sees them in place.
            copied_audio: list[Path] = []
            for src_audio, dst_audio in host_check['packaged_audio_copies']:
                dst_audio.parent.mkdir(parents=True, exist_ok=True)
                if dst_audio.resolve() != src_audio.resolve():
                    if dst_audio.exists() or dst_audio.is_symlink():
                        if not dst_audio.is_file() or file_hash(dst_audio) != file_hash(src_audio):
                            raise FileExistsError(dst_audio)
                    else:
                        shutil.copy2(src_audio, dst_audio)
                        created_audio.append(dst_audio)
                copied_audio.append(dst_audio)
                packaged_files.append(str(dst_audio))

            export_processed_project(working_snap, host_check['mutated'], staged_path, relocate_media=False)
            out_sha = file_hash(staged_path)
            packaged_files.insert(0, str(dest_path))
            all_packaged_files = [*packaged_files, str(manifest_path)]
            manifest_doc = {
                **summary,
                'file': str(dest_path),
                'manifest_path': str(manifest_path),
                'source_sha256': snap.sha256,
                'output_sha256': out_sha,
                'packaged_files': all_packaged_files,
            }
            atomic_json(staged_manifest, manifest_doc)

            job_root = Path(job).resolve()
            in_job = dest_path.resolve().is_relative_to(job_root)
            asset_paths = [p for p in (dest_path, manifest_path, *copied_audio)
                           if p.resolve().is_relative_to(job_root)]

            def apply(current):
                nonlocal published_dest, published_manifest
                if not publish_without_overwrite(staged_path, dest_path):
                    raise FileExistsError(dest_path)
                published_dest = True
                if not publish_without_overwrite(staged_manifest, manifest_path):
                    raise FileExistsError(manifest_path)
                published_manifest = True
                if in_job:
                    current['tuning']['active_project_path'] = str(dest_path)
                current['tuning']['host_finalization'] = {
                    'file': str(dest_path),
                    'manifest_path': str(manifest_path),
                    'target_host': host,
                    'host_ready': host_ready,
                    'blocker_count': len(blockers),
                }

            result = dict(manifest_doc)
            committed = commit_song_mutation(
                job, action='finalize_host_project', actor=actor, command_id=command_id,
                request_payload=payload, asset_paths=asset_paths,
                if_revision=doc.get('song_revision', 0), mutate_fn=apply,
                note=note or f'宿主工程就绪校验与打包（{host}，host_ready={host_ready}）',
                summary_zh='已完成宿主工程就绪校验与交付打包' if host_ready else '已完成宿主工程校验（存在待补齐阻断项）',
                result=result,
            )
            published = True
            return committed
        finally:
            staged_path.unlink(missing_ok=True)
            staged_manifest.unlink(missing_ok=True)
            if not published:
                if published_manifest:
                    manifest_path.unlink(missing_ok=True)
                if published_dest:
                    dest_path.unlink(missing_ok=True)
                for p in created_audio:
                    p.unlink(missing_ok=True)
    finally:
        if temp_conv_dir is not None:
            temp_conv_dir.cleanup()
