"""Benchmark aligned vocal excerpts or run the deterministic synthetic smoke test."""
import argparse
import json
from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_REPO_ROOT), str(_REPO_ROOT / 'src')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tools.separation_ablation import PARTITION_POLICIES, run_ablation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--manifest', type=Path)
    source.add_argument('--synthetic-smoke', action='store_true')
    source.add_argument('--inspect-onnx', type=Path)
    parser.add_argument('--candidate-config', type=Path)
    parser.add_argument('--models', nargs='+')
    parser.add_argument('--device', choices=('auto', 'webgpu', 'cpu'), default='auto',
                        help='Force ONNX worker device. MDX uses its native backend for webgpu.')
    parser.add_argument('--policies', nargs='+', choices=PARTITION_POLICIES, default=PARTITION_POLICIES)
    parser.add_argument('--output-dir', type=Path, default=Path('build/separation-ablation'))
    args = parser.parse_args()
    if args.inspect_onnx:
        from vwa.preparation.separation_onnx import inspect_onnx_contract
        print(json.dumps(inspect_onnx_contract(args.inspect_onnx), indent=2))
        return
    del args.inspect_onnx
    run_ablation(**vars(args))
    print(args.output_dir / 'ablation_report.md')


if __name__ == '__main__':
    main()
