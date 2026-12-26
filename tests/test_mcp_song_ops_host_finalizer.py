import tempfile
from unittest.mock import patch
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

from tests.factories import write_job
from vwa.state import host_finalizer as host, song_ops_service as songs


class SongOperationsTests(unittest.TestCase):
    def setUp(self):
        self.job = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.source = write_job(self.job)
        self.out = self.source.with_name('final.svp')

    def test_output_confined_to_job_and_no_overwrite(self):
        for path in (self.job / '..' / 'outside.svp', self.out.with_suffix('.vpr')):
            with self.assertRaises(ValueError):
                songs._destination(self.job, 'exports', 'song', '.svp', path)
        with self.assertRaises(FileExistsError):
            songs._destination(self.job, 'exports', 'song', '.svp', self.source)

    def test_inspection_bounds(self):
        for args in [dict(start_s=3, end_s=2), dict(offset=-1), dict(limit=501),
                     dict(track_index=-1), dict(anchor_limit=0)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                songs.inspect_tuning(self.job, source=self.source, **args)
        self.assertEqual(songs._preview(list(range(11)), 3), [0, 5, 10])

    def test_dry_run_never_publishes(self):
        with patch.object(host, 'commit_song_mutation') as commit:
            report = host.finalize_host_project(self.job, source=self.source, output=self.out, dry_run=True)
            self.assertGreater(report['total_vocal_notes'], 0)
            self.assertEqual(report['target_host'], 'svp')
            commit.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_failed_manifest_publication_rolls_back_project(self):
        before = self.source.read_bytes()
        manifest = self.out.with_suffix('.host_manifest.json')

        def conflict(**kwargs):
            manifest.write_bytes(b'concurrent writer')
            kwargs['mutate_fn']({'tuning': {}})

        with patch.object(host, 'commit_song_mutation', side_effect=lambda job, **kw: conflict(**kw)):
            with self.assertRaises(FileExistsError):
                host.finalize_host_project(self.job, source=self.source, output=self.out)
        self.assertFalse(self.out.exists())
        self.assertEqual(manifest.read_bytes(), b'concurrent writer')
        self.assertEqual(self.source.read_bytes(), before)
        self.assertFalse(list(self.out.parent.glob('.vwa-*')))


if __name__ == '__main__':
    unittest.main()
