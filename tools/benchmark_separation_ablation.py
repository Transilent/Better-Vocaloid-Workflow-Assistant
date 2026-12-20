"""Benchmark aligned vocal excerpts or run the deterministic synthetic smoke test."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from vwa.preparation.separation_ablation import MODELS, PARTITION_POLICIES, run_ablation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--manifest', type=Path)
    source.add_argument('--synthetic-smoke', action='store_true')
    parser.add_argument('--models', nargs='+', choices=MODELS, default=MODELS)
    parser.add_argument('--policies', nargs='+', choices=PARTITION_POLICIES, default=PARTITION_POLICIES)
    parser.add_argument('--output-dir', type=Path, default=Path('build/separation-ablation'))
    args = parser.parse_args()
    run_ablation(**vars(args))
    print(args.output_dir / 'ablation_report.md')


if __name__ == '__main__':
    main()
