"""Application source package and installation paths."""
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parent.parent
APP_ROOT = SOURCE_ROOT.parent


def installation_file(root, name):
    """Find source-checkout metadata or the installed portable equivalent."""
    root = Path(root)
    installed = root / name
    return installed if installed.is_file() else root / 'packaging' / name
