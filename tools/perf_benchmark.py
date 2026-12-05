"""Measure the desktop workspace with deterministic, disposable data."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))

from perf_benchmark_support import (
    Fixtures, configure_process, create_window, matches_filter, write_report,
)


DEFAULT_OUTPUT = Path(r'C:\vwa\work\perf-baseline')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('hardware', 'offscreen'), default='hardware')
    parser.add_argument('--output-dir', type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument('--tag', default='round1_baseline')
    parser.add_argument('--scenarios', help='Comma-separated scenario names or shell-style globs')
    parser.add_argument('--quick', action='store_true', help='Sample fewer interactions per scenario')
    args = parser.parse_args()
    if not args.tag or any(char not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for char in args.tag):
        parser.error('--tag must consist of letters, digits, underscores or hyphens')
    output = args.output_dir.resolve()

    # Delay application and Qt imports until every mutable application path is isolated.
    with tempfile.TemporaryDirectory(prefix='vwa-perf-', ignore_cleanup_errors=True) as directory:
        root = Path(directory).resolve()
        runtime = configure_process(root, args.mode)
        from perf_benchmark_scenarios import SCENARIOS

        selected = [scenario for scenario in SCENARIOS if matches_filter(scenario.name, args.scenarios)]
        if not selected:
            parser.error('--scenarios did not match any scenario')

        try:
            benchmark = create_window(runtime, args.mode, args.quick)
        except RuntimeError as error:
            print(f'{args.mode} startup failed: {error}', file=sys.stderr)
            return 2
        print(f"Qt {benchmark.environment['qt']} {benchmark.environment['graphics_api']} "
              f"on {benchmark.environment['platform']}", flush=True)
        try:
            fixtures = Fixtures(root)
            benchmark.fixtures = fixtures
            rows = []
            for scenario in selected:
                row = benchmark.run(scenario)
                rows.append(row)
                print(f"{scenario.name}: {row['status']} ({row['color']})", flush=True)
                if row['status'] == 'error':
                    print(row['traceback'], file=sys.stderr, flush=True)
            write_report(output, args.tag, benchmark, rows)
            return int(any(row['status'] == 'error' for row in rows))
        finally:
            benchmark.close()


if __name__ == '__main__':
    raise SystemExit(main())
