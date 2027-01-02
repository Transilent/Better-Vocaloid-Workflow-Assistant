"""Stage a portable, self-verifying editor handoff independently of publication."""
from collections.abc import Sequence
from dataclasses import asdict, replace
import hashlib
import itertools
import json
from pathlib import Path
import re
import shutil
import subprocess
import wave

from vwa.app.vwa_io import cached_file_hash, canonical_json, file_hash, resilient_tempdir
from vwa.delivery import handoff_subtitles as subs
from vwa.delivery.handoff_ae import build_ae_composition
from vwa.delivery.handoff_alpha import SUPPORTED_ALPHA_FPS, render_alpha_overlay
from vwa.delivery.handoff_jianying import build_jianying_draft
from vwa.delivery.handoff_otio import build_otio_timeline
from vwa.delivery.choreography_sources import build_song_choreography, load_aligned_pitch_curve
from vwa.delivery.pv_pianoroll import PianoRollConfig, render_pianoroll_overlay
from vwa.delivery.pv_midivisualizer import (
    detect_midivisualizer,
    render_midivisualizer_overlay,
    write_notes_midi,
)
from vwa.delivery.pv_clip_render import probed_sources
from vwa.delivery.pv_clip_slicer import ClipSliceConfig, ClipSource, build_clip_plan, clip_events_summary
from vwa.delivery.pv_sprite import SpriteConfig, build_sprite_plan, sprite_events_summary
from vwa.delivery.pv_sprite_render import aligned_vocal, render_sprite_overlay
from vwa.delivery.pv_sections import choreography_cues, slice_choreography_range, slice_cues_range
from vwa.delivery.timebase import output_frame
from vwa.delivery.pv_still import ASPECT_DIMENSIONS, probe_sample_clock

_GUIDE = """剪辑交接包 / Editor handoff
将 audio/Master.wav 放在时间线起点。所有字幕、分轨和标记均以该文件的第一帧为零点，无需再减去截取时间。
Premiere / DaVinci Resolve / 剪映：导入 Lyrics.srt，与主音频起点对齐。译文可放在独立轨道。
After Effects (AE) / AviUtl2 / YMM4：导入音频和插画，按编辑器支持的脚本或插件读取字幕。
ASS 保留排版，增强 LRC 保留逐字时间。CSV 供核对或脚本读取，帧号指音频采样帧。
Keep the folders together. Place all tracks at the same origin. Check the project timecode before importing SRT.
Run after-effects/BuildComposition.jsx from After Effects. The script embeds Composition.json data.
Notes.csv lists PCM and video frames. Track indices are zero-based, filenames and editor labels one-based.
VWA Notes guide nulls hold Pitch, Velocity (-1 if unknown), Flip and Duration (seconds) at each onset.
Purple OTIO markers show note onsets. Chords share one trigger. Sustains from before the cut stay in CSV.
AviUtl2 + AutoZWJ users can import Lyrics.lrc onto a styled template object.
Stems are muted. Enable the lyric overlay only after hiding the editable text. Layer order from bottom to top is sprite, piano roll, lyrics.
Open timeline/Song.otio in a compatible editor. Check stem mutes before playback.
Import PNGs as a sequence from frame 000000 using the manifest frame rate.
Jianying drafts are experimental. Keep the original pack and relink media if needed.
See manifest.json for the original sample range, hashes, and warnings.
"""


_PRIVATE_PATH_RE = re.compile(
    r'(?i)(?:[a-z]:[\\/][^\s,;\"\')]+|file://[^\s,;\"\')]+|\\\\[^\s\\]+[\\/][^\s,;\"\')]+'
    r'|/(?:Users|home|private|var|tmp|etc|opt|mnt|Volumes)/[^\s,;\"\')]+)'
)


def _sanitize_warning(text: str, root: Path | None = None) -> str:
    cleaned = str(text or '')
    if root is not None:
        for variant in (str(root), root.as_posix()):
            if variant:
                cleaned = cleaned.replace(variant, '<path>')
    cleaned = _PRIVATE_PATH_RE.sub('<path>', cleaned)
    return cleaned.strip() or 'Check source alignment.'


def _sanitize_clip_label(label: str, root: Path | None = None) -> str:
    cleaned = str(label or '')
    if root is not None:
        for variant in (str(root), root.as_posix()):
            if variant:
                cleaned = cleaned.replace(variant, '')
    cleaned = _PRIVATE_PATH_RE.sub('', cleaned)
    cleaned = re.sub(r'[\\/:\x00-\x1f]+', '_', cleaned).strip(' _')
    return cleaned


def _audio_via_ffmpeg(source: Path, target: Path, left: int, right: int, rate: int, ffmpeg_path) -> bool:
    from vwa.app.common import load_config
    ffmpeg = str(ffmpeg_path or load_config().get('ffmpeg') or '')
    if not ffmpeg or not Path(ffmpeg).is_file():
        return False
    filters = f'aresample={rate},apad,atrim=start_sample={left}:end_sample={right},asetpts=PTS-STARTPTS'
    proc = subprocess.run(
        [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y',
         '-i', str(source), '-vn', '-af', filters, '-ar', str(rate), '-c:a', 'pcm_s16le', str(target)],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        timeout=180, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    return proc.returncode == 0 and probe_sample_clock(target) == (rate, right - left)


def _audio(source, target, left, right, clock, check, *, ffmpeg_path=None):
    source = Path(source)
    target = Path(target)
    expected_frames = right - left
    native = probe_sample_clock(source)
    if native == (clock.sample_rate, clock.duration_frames):
        if left == 0 and right == clock.duration_frames and source.suffix.lower() == '.wav':
            shutil.copyfile(source, target)
            if target.stat().st_size != source.stat().st_size:
                raise ValueError('Audio copy failed')
        else:
            try:
                import soundfile as sf
            except ImportError:
                with wave.open(str(source), 'rb') as src, wave.open(str(target), 'wb') as dst:
                    dst.setparams(src.getparams())
                    src.setpos(left)
                    for pos in range(left, right, 65536):
                        check()
                        dst.writeframesraw(src.readframes(min(65536, right - pos)))
            else:
                with sf.SoundFile(str(source)) as src:
                    subtype = src.subtype if sf.check_format('WAV', src.subtype) else 'FLOAT'
                    with sf.SoundFile(str(target), 'w', src.samplerate, src.channels, subtype=subtype) as dst:
                        src.seek(left)
                        for block in src.blocks(blocksize=65536, frames=expected_frames, dtype='float64'):
                            check()
                            dst.write(block)
    else:
        check()
        if not _audio_via_ffmpeg(source, target, left, right, clock.sample_rate, ffmpeg_path):
            # Pure-Python/numpy fallback for resampling & padding/trimming PCM WAV/FLAC when FFmpeg is absent.
            import numpy as np
            import soundfile as sf
            data, src_rate = sf.read(str(source), dtype='float32', always_2d=True)
            check()
            if src_rate != clock.sample_rate and len(data) > 0:
                target_len = max(1, round(len(data) * clock.sample_rate / src_rate))
                x_old = np.linspace(0.0, 1.0, len(data), endpoint=False)
                x_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
                data = np.column_stack([np.interp(x_new, x_old, data[:, ch]) for ch in range(data.shape[1])]).astype(np.float32)
            if len(data) < right:
                pad = np.zeros((right - len(data), data.shape[1]), dtype=np.float32)
                data = np.vstack([data, pad]) if len(data) else pad
            sliced = data[left:right]
            sf.write(str(target), sliced, clock.sample_rate, subtype='PCM_16')
    if probe_sample_clock(target) != (clock.sample_rate, expected_frames):
        raise ValueError('Incorrect output frame count')


def _cover(source, target, ffmpeg_path):
    if source.suffix.lower() == '.png':
        shutil.copyfile(source, target)
        if not target.is_file() or target.stat().st_size != source.stat().st_size:
            raise ValueError('Artwork copy failed')
    else:
        from vwa.app.common import load_config
        subprocess.run([str(ffmpeg_path or load_config()['ffmpeg']), '-nostdin', '-loglevel', 'error', '-i', str(source),
                        '-frames:v', '1', str(target)], check=True, timeout=60,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def _markers(ir, fps):
    rate = ir.clock.sample_rate
    for name, rows, field in [('Sections', ir.sections, 'label'), ('Lyrics', ir.lyrics, 'text')]:
        yield name, subs.render_markers_csv(
            (dict(start_frame=r.start, end_frame=r.end, start_seconds=r.start / rate,
                  end_seconds=r.end / rate, **{field: getattr(r, field)}) for r in rows),
            columns=['start_frame', 'end_frame', 'start_seconds', 'end_seconds', field])
    yield 'Beats', subs.render_markers_csv(
        (dict(frame=b.frame, seconds=b.frame / rate, strength=b.strength) for b in ir.beats),
        columns=['frame', 'seconds', 'strength'])

    if ir.notes:
        columns = ['note_id', 'track', 'channel', 'pitch', 'velocity', 'start_pcm', 'end_pcm',
                   'start_frame', 'end_frame', 'carried_over', 'lyric']
        rows, tracks = [], {}
        for n in ir.notes:
            row = dict(note_id=n.note_id, track=n.track_index, channel=n.channel, pitch=n.pitch,
                       velocity=n.velocity, start_pcm=n.start, end_pcm=n.end,
                       start_frame=output_frame(n.start, rate, fps), end_frame=output_frame(n.end, rate, fps),
                       carried_over=n.carried_over, lyric=n.lyric)
            rows.append(row)
            tracks.setdefault(n.track_index, []).append(row)
        yield 'Notes', subs.render_markers_csv(rows, columns=columns)
        if len(tracks) > 1:
            for track, items in sorted(tracks.items()):
                yield f'Notes-Track-{track + 1:02d}', subs.render_markers_csv(items, columns=columns)


def build_handoff_pack(job_dir, *, mix_audio_path, ir=None, lyrics_source=None, translation_cues=None,
                       start_frame=None, end_frame=None, cover_path=None, include_cover=True,
                       include_stems=False, stems=None, output_dir=None, cancel=None,
                       aspect='16:9', lyric_style='karaoke', include_ae=True, include_otio=True,
                       alpha_preset='none', alpha_fps=30, include_jianying_draft=False,
                       jizura_ae_path=None, ffmpeg_path=None, progress=None,
                       sprite_config: SpriteConfig | None = None, include_sprite_overlay: bool = False,
                       clip_sources: Sequence[ClipSource] | None = None, clip_config: ClipSliceConfig | None = None,
                       include_clip_timeline: bool = False, score_path=None,
                       pianoroll_config: PianoRollConfig | None = None, include_pianoroll_overlay: bool = False,
                       pianoroll_engine: str = 'builtin', midivisualizer_path=None):
    """Return the final directory after validating all staged payloads."""
    def check():
        if cancel and cancel():
            raise InterruptedError('Handoff cancelled')

    check()
    if alpha_preset not in ('none', 'prores_4444', 'png_sequence') or alpha_fps not in SUPPORTED_ALPHA_FPS:
        raise ValueError('Invalid handoff settings')
    width, height = ASPECT_DIMENSIONS[aspect]
    mix = Path(mix_audio_path).resolve()
    root = Path(job_dir).resolve() if job_dir else mix.parent
    parent = Path(output_dir) if output_dir else root / 'delivery/handoff'
    extra_warnings = []
    if ir is not None and ir.assets.get('mix', {}).get('sha256') != cached_file_hash(mix):
        extra_warnings.append('Choreography IR did not match current mix; rebuilt automatically.')
        ir = None
    ir = ir or build_song_choreography(root, mix_audio_path=mix, lyrics_source=lyrics_source,
                                        score_path=score_path)
    rate = ir.clock.sample_rate
    left = start_frame if start_frame is not None else 0
    right = end_frame if end_frame is not None else ir.clock.duration_frames
    clip = slice_choreography_range(ir, left, right)
    cues = choreography_cues(clip)
    translations = slice_cues_range(translation_cues or [], left / rate, right / rate)
    warnings = [_sanitize_warning(w, root) for w in (*ir.warnings, *extra_warnings)]
    with resilient_tempdir(parent, prefix='.handoff-', stale_seconds=0) as tmp:
        stage = tmp / 'pack'
        files = []

        def path(name):
            check()
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            return target

        def record(name, role):
            target = path(name)
            row = dict(path=name, role=role, bytes=target.stat().st_size, sha256=file_hash(target, check=check))
            files.append(row)
            return dict(path=name, sha256=row['sha256'])

        def write(name, text, role):
            path(name).write_text(text, encoding='utf-8', newline='\n')
            return record(name, role)

        master = 'audio/Master.wav'
        _audio(mix, path(master), left, right, ir.clock, check, ffmpeg_path=ffmpeg_path)
        assets = {'mix': record(master, 'master')}
        slice_clips = include_clip_timeline and bool(clip_sources)
        has_sprite_config = bool(sprite_config and sprite_config.closed_path)
        if stems is None and (slice_clips or include_stems or has_sprite_config):
            from vwa.state.project_state import read_project, resolve_paths
            stems = resolve_paths(root, read_project(root)).get('preparation', {}).get('stems', {})
        cuts = {}
        guide = _GUIDE
        if slice_clips:
            config = clip_config or ClipSliceConfig()
            staged = []
            for i, source in enumerate(probed_sources(clip_sources, ffmpeg_path), 1):
                original = Path(source.path)
                name = f'clips/Clip-{i:02d}{original.suffix.lower()}'
                shutil.copyfile(original, path(name))
                record(name, 'clip_source')
                label = _sanitize_clip_label(source.label, root)
                staged.append(replace(source, path=name, label=label))
            events = build_clip_plan(clip, staged, config, fps=alpha_fps, audio_offset_samples=left,
                                     vocal_audio_path=aligned_vocal(stems, ir.clock), mix_audio_path=mix)
            cuts = dict(clip_sources=staged, clip_events=events)
            rows = (dict(asdict(e), path=staged[e.source_index].path) for e in events)
            write('markers/Clips.csv', subs.render_markers_csv(rows, columns=[
                'track_index', 'start_frame', 'end_frame', 'source_index', 'source_start_seconds',
                'flip_x', 'hold_tail', 'pitch', 'label', 'path']), 'markers')
            guide += ('Clips.csv uses zero-based video frames with exclusive ends at the manifest frame rate.\n'
                      'Relink muted footage from clips/. Check flip_x and hold_tail metadata in your editor.\n')
        if include_stems:
            for role in ('vocals', 'instrumental', 'backing'):
                source = stems.get(role) or (stems.get('lead') if role == 'vocals' else None)
                if not source or not Path(source).is_file():
                    warnings.append(f'Skipped missing {role} stem.')
                    continue
                stem_path = Path(source)
                stem_clock = probe_sample_clock(stem_path)
                name = f'audio/{role.title()}.wav'
                try:
                    _audio(stem_path, path(name), left, right, ir.clock, check, ffmpeg_path=ffmpeg_path)
                    if stem_clock != (rate, ir.clock.duration_frames):
                        warnings.append(f'Resampled or aligned {role} stem to match mix clock.')
                    record(name, role)
                except (OSError, ValueError, RuntimeError):
                    warnings.append(f'Skipped unreadable {role} stem.')
        if include_cover and cover_path:
            _cover(Path(cover_path), path('artwork/Cover.png'), ffmpeg_path)
            assets['cover'] = record('artwork/Cover.png', 'cover')
        sprites = {}
        sprite_sources = {}
        if has_sprite_config:
            for state, source in sprite_config.images().items():
                name = f'artwork/sprites/{state}.png'
                _cover(source, path(name), ffmpeg_path)
                record(name, 'sprite_source')
                sprites[state + '_path'] = str(stage / name)
                sprite_sources[state] = name
        if cues:
            ass = subs.render_karaoke_ass(cues, width=width, height=height, style_mode=lyric_style,
                                          translation_cues=translations, sample_rate=rate)
            write('subtitles/Lyrics.ass', ass, 'lyrics')
            for suffix, render in [('lrc', subs.render_lrc), ('enhanced.lrc', subs.render_enhanced_lrc),
                                   ('vtt', subs.render_vtt), ('srt', subs.render_srt)]:
                assets['lyrics'] = write('subtitles/Lyrics.' + suffix, render(cues), 'lyrics')
        else:
            warnings.append('No timed lyrics in this range.')
        if translations:
            write('subtitles/Translation.srt', subs.render_srt(translations), 'translation')
        for name, text in _markers(clip, alpha_fps):
            asset = write(f'markers/{name}.csv', text, 'markers')
            if name == 'Notes':
                assets['score'] = asset
        if include_pianoroll_overlay and clip.notes:
            write_notes_midi(clip.notes, rate, path('markers/Notes.mid'))
            record('markers/Notes.mid', 'midi')
        # Rebase references and exclude unconstrained diagnostic metadata from external projects.
        clip = replace(clip, assets=assets, warnings=warnings,
                       lyrics=[replace(line, source=assets['lyrics']['path']) for line in clip.lyrics],
                       features={k: v for k, v in clip.features.items() if k == 'tempo' and isinstance(v, (int, float))})
        sprite_timeline = None
        if sprites:
            staged_sprite_config = replace(sprite_config, **sprites)
            sprite_timeline = build_sprite_plan(
                clip, staged_sprite_config, fps=alpha_fps,
                vocal_audio_path=aligned_vocal(stems or {}, ir.clock),
                mix_audio_path=mix, audio_offset_samples=left,
            )
        duration = (right - left) / rate
        overlays = []
        draft = None
        roll_engine_used = None
        if alpha_preset != 'none':
            options = dict(preset=alpha_preset, fps=alpha_fps, width=width, height=height,
                           ffmpeg_path=ffmpeg_path, progress=progress, cancel=cancel)
            if include_sprite_overlay and sprites:
                overlays.append(render_sprite_overlay(stage, clip, staged_sprite_config,
                                                       vocal_audio_path=aligned_vocal(stems or {}, ir.clock),
                                                       mix_audio_path=mix, audio_offset_samples=left, **options))
            if include_pianoroll_overlay:
                roll_config = pianoroll_config or PianoRollConfig()
                vis_rendered = False
                if pianoroll_engine == 'midivisualizer':
                    vis_exe = str(midivisualizer_path or '').strip()
                    if not vis_exe or not Path(vis_exe).is_file():
                        vis_exe = detect_midivisualizer(vis_exe).get('path', '')
                    if not clip.notes:
                        warnings.append('MIDIVisualizer requires notes; fell back to built-in piano roll.')
                    elif not vis_exe or not Path(vis_exe).is_file():
                        warnings.append('MIDIVisualizer executable unavailable; fell back to built-in piano roll.')
                    else:
                        try:
                            vis_overlay = render_midivisualizer_overlay(
                                stage, stage / 'markers/Notes.mid', exe_path=vis_exe,
                                width=width, height=height, fps=alpha_fps, preset=alpha_preset,
                                ffmpeg_path=ffmpeg_path, cancel=cancel,
                            )
                            overlays.append(dict(vis_overlay, engine='midivisualizer'))
                            roll_engine_used = 'midivisualizer'
                            vis_rendered = True
                        except (RuntimeError, ValueError, OSError):
                            warnings.append('MIDIVisualizer failed to render; fell back to built-in piano roll.')
                if not vis_rendered:
                    curve = load_aligned_pitch_curve(root, clip) if roll_config.show_f0 else None
                    if clip.notes or (curve is not None and curve[2].any()):
                        roll_overlay = render_pianoroll_overlay(stage, clip, roll_config, pitch_curve=curve, **options)
                        overlays.append(dict(roll_overlay, engine='builtin'))
                        roll_engine_used = 'builtin'
                    else:
                        warnings.append('Skipped piano roll without notes or voiced pitch.')
            if cues:
                alpha = render_alpha_overlay(stage, ass, duration_seconds=duration, **options)
                overlays.append(dict(alpha, role='lyrics_overlay'))
            else:
                warnings.append('Skipped overlay without timed lyrics.')
        check()
        if include_otio:
            build_otio_timeline(stage, clip, fps=alpha_fps, overlays=overlays, **cuts)
        if include_jianying_draft:
            draft = build_jianying_draft(stage, master_audio=stage / master, duration_seconds=duration,
                                         srt_path=stage / 'subtitles/Lyrics.srt' if cues else None,
                                         cover_path=stage / 'artwork/Cover.png' if 'cover' in assets else None,
                                         title=mix.stem, warnings=warnings, width=width, height=height,
                                         fps=alpha_fps, **cuts)
        if include_ae:
            build_ae_composition(stage, clip, width=width, height=height, fps=alpha_fps,
                                 translations=translations, overlays=overlays, **cuts)
            animation = Path(jizura_ae_path) if jizura_ae_path else root / 'delivery/jizura-ae.json'
            if animation.is_file():
                from vwa.delivery.jizura_studio import jizura_install_dir
                try:
                    data = json.loads(animation.read_bytes())
                    if _PRIVATE_PATH_RE.search(canonical_json(data)):
                        raise ValueError('Private path')
                except (ValueError, OSError):
                    warnings.append('Skipped invalid or non-portable JIZURA animation.')
                else:
                    shutil.copyfile(animation, path('after-effects/JizuraAnimation.json'))
                    script = next(jizura_install_dir().rglob('JIZURA_AE.jsx'), None)
                    if script:
                        shutil.copyfile(script, path('after-effects/JIZURA_AE.jsx'))
        for folder in ('after-effects', 'timeline', 'overlays', 'jianying'):
            for item in sorted((stage / folder).rglob('*')):
                if item.is_file():
                    record(item.relative_to(stage).as_posix(), folder)
        write('choreography.json', canonical_json(clip.to_dict(), pretty=True), 'choreography')
        write('README.txt', guide, 'guide')
        manifest = dict(schema='vwa.handoff/v1', timebase=dict(sample_rate=rate, domain='mix_pcm',
                                                                  fps_num=alpha_fps, fps_den=1),
                        editors=dict(ae=include_ae, otio=include_otio, jianying=draft or
                                     dict(experimental=True, requested=include_jianying_draft, generated=False)),
                        range=dict(start_frame=left, end_frame=right), files=files, warnings=warnings)
        if cuts:
            manifest['clip_timeline'] = dict(config=asdict(config), sources=[asdict(s) for s in staged],
                                             **clip_events_summary(events))
        if sprite_timeline is not None:
            manifest['sprite_timeline'] = dict(preset=sprite_config.preset, sources=sprite_sources,
                                               event_count=len(sprite_timeline),
                                               **sprite_events_summary(sprite_timeline))
        if overlays:
            manifest['alpha'] = overlays[0]
            manifest['overlays'] = overlays
        if roll_engine_used:
            manifest['pianoroll'] = dict(engine=roll_engine_used)
        payload = canonical_json(manifest, pretty=True).encode()
        path('manifest.json').write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()
        for row in files:
            check()
            if not path(row['path']).is_file():
                raise ValueError('Handoff verification failed')
        safe = re.sub(r'[^\w.-]+', '_', mix.stem).strip(' .')[:60] or 'Mix'
        for number in itertools.count(1):
            check()
            target = parent / (f'{safe}-{digest[:10]}' + (f'-{number}' if number > 1 else ''))
            if target.exists():
                continue
            try:
                stage.rename(target)
            except FileExistsError:
                continue
            return target
