"""Launch the Qt Quick application from the canonical source tree."""
from pathlib import Path
import sys

SRC = Path(__file__).resolve().parent
if str(SRC) != sys.path[0]:
    sys.path.insert(0, str(SRC))

if __name__ == "__main__":
    from vwa.app.launch import run

    run()
