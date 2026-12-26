# VWA tests

Name files `test_<domain>_<behavior>.py`. The runner discovers files automatically.
Maintenance profiles match whole underscore-separated tokens, so
`test_tuning_score_matching.py` runs under `VWA.ps1 run-test --domain tuning`.
Keep milestones out of filenames. The architecture guard rejects `test_wave*`,
`test_phase*`, `test_stage*`, `test_tier*`, `test_p0_*` and numbered
`test_m*` milestones such as `test_m3_*`. Domain names like `mixdown` remain valid.

## Verification tiers

- **L0** runs isolated Python tests with small deterministic fixtures. Use
  `VWA.ps1 py -B tests/run_tests.py --ci-l0 --jobs 4`. Keep network calls,
  installed models, Qt imports and personal state out of the required path.
- **Qt6 offscreen** exercises controllers and QML with a single QGuiApplication.
  Register Qt-only files in `QT6_TESTS` in `run_tests.py`. Add hybrid files to
  `CI_L0_HYBRID_TESTS` and guard Qt cases with `unittest.skipUnless` and lazy imports.
  Use `tests/qt_harness.py` for runtime detection, event pumping, item lookup
  and warning capture. Keep QObject parents alive through cleanup.
- **L1** uses installed runtimes, binaries or models. Declare resources in
  `L1_RUNTIME_REQUIREMENTS` and run the isolated runner without light mode.
- **L2** runs `VWA.ps1 golden-check --full` from the maintenance root. Inspect
  the JSON receipt under `work/runs` or pass `--out <path>`. The material field
  distinguishes the local hhz fixture from synthetic fallback. Synthetic mode
  checks DSP parity without the fixture-specific acoustic thresholds.
  Record human listening separately from automated results.

## Writing tests

Use unittest cases with a main entry point for individual execution. Share
small builders through `tests/factories.py` and avoid importing other test suites.
Use temporary workspaces with `ignore_cleanup_errors=True`. Prefer behavioral
assertions on outputs, failure recovery and persisted state. Reserve AST guards
for structural invariants such as import boundaries. Exercise representative
failures before changing an existing guard.
