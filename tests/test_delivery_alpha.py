"""Check the silent overlay contract, including decoded antialiased edges when FFmpeg is present."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from vwa.delivery import handoff_alpha as alpha

_ROOT = Path(__file__).resolve().parents[1]
_FFMPEG = next((str(p) for p in (_ROOT / 'dependencies/ffmpeg/ffmpeg.exe',
                                 _ROOT.parent / 'preview/vwa/dependencies/ffmpeg/ffmpeg.exe')
                if p.is_file()), shutil.which('ffmpeg'))
_ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,150,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,Wave"""


class AlphaTests(unittest.TestCase):
    def test_presets(self):
        for preset, fmt in [('prores_4444', 'yuva444p10le'), ('png_sequence', 'rgba')]:
            command = alpha.build_alpha_overlay_command('ffmpeg', 'lyrics.ass', 'output', duration_seconds=1,
                                                        preset=preset)
            self.assertEqual(command[command.index('-pix_fmt') + 1], fmt)
            self.assertIn('-an', command)
            self.assertIn('alpha=1,format=gbrap,unpremultiply=inplace=1', command[command.index('-vf') + 1])
            if preset == 'prores_4444':
                for option, value in [('-alpha_bits', '16'), ('-profile:v', '4'), ('-colorspace', 'bt709')]:
                    self.assertEqual(command[command.index(option) + 1], value)
            size = alpha.estimate_alpha_overlay_bytes(180, preset, 30)
            self.assertGreater(size, 0)
            self.assertEqual(alpha.estimate_alpha_overlay_bytes(180, preset, 60), 2 * size)
        with self.assertRaises(ValueError):
            alpha.build_alpha_overlay_command('ffmpeg', 'x', 'y', duration_seconds=1, preset='h264')

    def test_receipt_and_short_decode(self):
        # Wave U4 (DP-4): _verify validates output frame files / fast 1-frame alphaextract without full-stream -xerror.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, \
                patch.object(alpha, '_run_ffmpeg_progress'), patch.object(alpha.subprocess, 'run') as verify:
            root = Path(tmp)
            for preset, bits in [('png_sequence', 8), ('prores_4444', 16)]:
                if preset == 'png_sequence':
                    png_dir = root / 'overlays/png'
                    png_dir.mkdir(parents=True, exist_ok=True)
                    for i in range(60):
                        (png_dir / f'Lyrics_{i:06d}.png').write_bytes(b'\x89PNG\r\n\x1a\nfake')
                else:
                    mov = root / 'overlays/Lyrics-4444.mov'
                    mov.parent.mkdir(parents=True, exist_ok=True)
                    mov.write_bytes(b'MOV-STUB')
                verify.return_value = subprocess.CompletedProcess(['ffmpeg'], 0, stdout=b'', stderr=b'')
                receipt = alpha.render_alpha_overlay(tmp, _ASS, duration_seconds=1, preset=preset,
                                                     fps=60, ffmpeg_path='unused')
                self.assertIn('alphaextract', verify.call_args.args[0])
                self.assertNotIn('-xerror', verify.call_args.args[0])
                self.assertEqual(receipt['frame_rate'], {'num': 60, 'den': 1})
                self.assertEqual(receipt['source_alpha_bits'], 8)
                self.assertEqual(receipt['encoded_alpha_bits'], bits)
                self.assertEqual(receipt['color_primaries'], 'bt709')
                self.assertFalse(receipt['audio'])
                if preset == 'png_sequence':
                    (root / 'overlays/png/Lyrics_000059.png').unlink()
                    with self.assertRaises(ValueError):
                        alpha.render_alpha_overlay(tmp, _ASS, duration_seconds=1, preset=preset,
                                                   fps=60, ffmpeg_path='unused')
                else:
                    (root / 'overlays/Lyrics-4444.mov').write_bytes(b'')
                    with self.assertRaises(ValueError):
                        alpha.render_alpha_overlay(tmp, _ASS, duration_seconds=1, preset=preset,
                                                   fps=60, ffmpeg_path='unused')

    @unittest.skipUnless(_FFMPEG, 'FFmpeg unavailable')
    def test_mattes(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            (root / 'lyrics.ass').write_text(_ASS, encoding='utf-8')

            def decode(*args):
                raw = subprocess.check_output([_FFMPEG, '-v', 'error', *args, '-frames:v', '1',
                                               '-pix_fmt', 'rgba', '-f', 'rawvideo', '-'], cwd=root, timeout=60)
                return np.frombuffer(raw, dtype='uint8').reshape(-1, 4)

            raw = decode('-f', 'lavfi', '-i', 'color=c=black@0.0:s=1920x1080:r=30:d=1,format=rgba',
                         '-vf', 'ass=lyrics.ass:alpha=1')
            edge = (raw[:, 3] > 10) & (raw[:, 3] < 245)
            self.assertGreater(edge.sum(), 100)
            np.testing.assert_allclose(raw[edge, 0], raw[edge, 3], atol=1)
            for preset, bits in [('png_sequence', 8), ('prores_4444', 16)]:
                receipt = alpha.render_alpha_overlay(root, _ASS, duration_seconds=1, preset=preset, ffmpeg_path=_FFMPEG)
                self.assertEqual(receipt['frame_count'], 30)
                self.assertEqual(receipt['alpha_mode'], 'straight')
                self.assertEqual(receipt['encoded_alpha_bits'], bits)
                self.assertFalse(receipt['audio'])
                frame = decode('-i', receipt['path'])
                self.assertEqual(frame[0, 3], 0)
                self.assertEqual(frame[:, 3].max(), 255)
                coverage = frame[edge, 3:] / 255.
                for matte in ([0]*3, [255]*3, [255, 0, 0], [0, 0, 255]):
                    actual = frame[edge, :3] * coverage + matte * (1 - coverage)
                    expected = raw[edge, :3] + matte * (1 - raw[edge, 3:] / 255.)
                    np.testing.assert_allclose(actual, expected, atol=5)


if __name__ == '__main__':
    unittest.main()
