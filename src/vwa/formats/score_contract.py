"""Score inputs accepted natively for Chorus reference alignment and handoff.

For the full list of all 16 exportable singing-synth / score project formats,
see ``vwa.formats.conversion_registry.PROJECT_FORMATS`` and
``PROJECT_PRIMARY_SUFFIXES``.
"""
from __future__ import annotations

from vwa.formats.conversion_registry import NATIVE_INSPECT_FORMATS, SPECS_BY_ID

_NATIVE_SCORE_ORDER: tuple[str, ...] = ('svp', 'ustx', 'vpr', 'vprx', 'vsqx', 'acep', 'ufdata')

SCORE_SUFFIXES: tuple[str, ...] = (
    *SPECS_BY_ID['mid'].extensions,
    *(
        ext
        for fmt in _NATIVE_SCORE_ORDER
        if fmt in NATIVE_INSPECT_FORMATS
        for ext in SPECS_BY_ID[fmt].extensions
    ),
)
