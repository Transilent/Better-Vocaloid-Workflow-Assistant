"""Benchmark M6B white-box vocal expression axes on real multi-language tracks or synthetic smoke."""
import argparse
from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_REPO_ROOT), str(_REPO_ROOT / 'src')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tools.mimicry_ablation import run_ablation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--manifest', type=Path)
    source.add_argument('--synthetic-smoke', action='store_true')
    parser.add_argument('--strength', type=float, default=0.6)
    parser.add_argument('--no-rmvpe', action='store_true')
    parser.add_argument('--output-dir', type=Path, default=Path('build/vocal-mimicry-ablation'))
    args = parser.parse_args()
    run_ablation(
        manifest=args.manifest,
        synthetic_smoke=args.synthetic_smoke,
        output_dir=args.output_dir,
        strength=args.strength,
        use_rmvpe=not args.no_rmvpe,
    )
    print(args.output_dir / 'ablation_report.md')


if __name__ == '__main__':
    main()
