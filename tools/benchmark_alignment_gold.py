"""Benchmark installed alignment models or exported TextGrids against GTSinger."""
import argparse
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_REPO_ROOT), str(_REPO_ROOT / 'src')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tools.alignment_benchmark import run_benchmark


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--manifest', type=Path)
    source.add_argument('--synthetic-smoke', action='store_true')
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--sofa-model-dir', type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(ignore_cleanup_errors=True) as cache:
        os.environ['NUMBA_CACHE_DIR'] = cache
        result = run_benchmark(**vars(args))
    print(args.output_dir / 'alignment_report.md')
    for failure in result['unavailable']:
        print(failure, file=sys.stderr)
    return 0 if result['clips'] else 1


if __name__ == '__main__':
    sys.exit(main())
