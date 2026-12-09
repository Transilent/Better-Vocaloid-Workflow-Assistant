"""Start the Qt Quick desktop; write native startup errors for the launcher."""
import os
import sys
import traceback

from vwa import APP_ROOT as ROOT, DATA_ROOT


def _maybe_run_full_migrator():
    """If a 2-hop full-package migration handoff is pending, open the migrator first."""
    import json

    handoff = DATA_ROOT / 'cache/updates/full-migrator-handoff.json'
    if not handoff.is_file():
        return None
    try:
        data = json.loads(handoff.read_text(encoding='utf-8-sig'))
        target_version = str(data.get('target_version') or '').strip()
        source = str(data.get('source') or 'auto').strip()
        if not target_version:
            return None
        from vwa.app.full_package_migrator import is_core_era
        # A failed or interrupted side-by-side update must not block starting the old app.
        # Its own update action can reopen the helper and resume the cached package.
        if is_core_era(target_version):
            return None
        from vwa.ui import full_package_migrator_ui
        rc = full_package_migrator_ui.run_gui(ROOT, target_version, source)
        return None if rc == 2 else rc
    except Exception:
        return None


def main(argv=None):
    if os.environ.get('VWA_TESTING') != '1':
        try:
            from vwa.app.data_migration import auto_migrate_on_first_run
            auto_migrate_on_first_run(ROOT, DATA_ROOT)
        except (OSError, ValueError, ImportError) as exc:
            import logging
            logging.getLogger(__name__).debug('First-run data migration skipped: %s', exc)
    migrator_rc = _maybe_run_full_migrator()
    if migrator_rc is not None:
        return migrator_rc
    from vwa.ui.quick_app import main as start
    args = sys.argv[1:] if argv is None else argv
    # Existing shortcut arguments still resolve to the single desktop entry.
    return start([value for value in args if value != '--quick'])


def run():
    if sys.pycache_prefix is None:
        pycache_dir = DATA_ROOT / 'cache/pycache'
        try:
            pycache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        sys.pycache_prefix = os.environ.setdefault('PYTHONPYCACHEPREFIX', str(pycache_dir))
    log = None
    original_stdout, original_stderr = sys.stdout, sys.stderr
    captured_faults = False
    try:
        if '--desktop' in sys.argv:
            try:
                DATA_ROOT.mkdir(parents=True, exist_ok=True)
                path = DATA_ROOT / 'launcher.log'
                if path.is_file() and path.stat().st_size >= 2 * 1024**2:
                    path.replace(DATA_ROOT / 'launcher.log.1')
                log = path.open('a', encoding='utf-8', buffering=1)
                sys.stdout = sys.stderr = log
                if os.name != 'nt':
                    import faulthandler
                    faulthandler.enable(log)
                    captured_faults = True
            except OSError:
                pass
            try:
                from vwa.app.crash_dump import enable_crash_capture
                enable_crash_capture(DATA_ROOT)
            except OSError:
                pass
        result = main()
    except Exception as error:
        from vwa.app.operation_diagnostics import journal_for
        journal_for(DATA_ROOT).problem('startup', error)
        traceback.print_exc()
        result = 1
    finally:
        try:
            from vwa.app.operation_diagnostics import close_journal
            close_journal(DATA_ROOT)
        finally:
            if log is not None:
                if captured_faults:
                    faulthandler.disable()
                sys.stdout, sys.stderr = original_stdout, original_stderr
                log.close()
    sys.exit(result)
