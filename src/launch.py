"""Launch the Qt Quick application from the canonical source tree."""
import os
import sys

if __name__ == "__main__" and sys.pycache_prefix is None:
    sys.pycache_prefix = os.environ.setdefault(
        "PYTHONPYCACHEPREFIX", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                          "cache", "pycache"),
    )

from pathlib import Path

SRC = Path(__file__).resolve().parent
if str(SRC) != sys.path[0]:
    sys.path.insert(0, str(SRC))


def _activate_portable_bytecode() -> None:
    if sys.dont_write_bytecode:
        return
    seed = SRC.parent / "cache" / "pycache" / "portable" / "src"
    if not seed.is_dir():
        return
    from importlib.util import cache_from_source

    # CPython includes the absolute source directory after the cache prefix.
    # Install the relocatable seed in that directory in one rename.
    destination = Path(cache_from_source(str(SRC / "launch.py"))).parent
    if destination.exists():
        return
    import shutil
    import tempfile

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent, ignore_cleanup_errors=True) as work:
            staged = Path(work) / "src"
            shutil.copytree(seed, staged)
            staged.rename(destination)
    except OSError:
        # A concurrent launcher or a read-only installation can use the
        # normal source import path.
        return


if __name__ == "__main__":
    _activate_portable_bytecode()
    from vwa.app.launch import run

    run()
