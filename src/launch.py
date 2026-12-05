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

if __name__ == "__main__":
    from vwa.app.launch import run

    run()
