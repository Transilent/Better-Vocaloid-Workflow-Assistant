"""Compatibility name for the shared lyric timeline codecs."""
import sys
from vwa.formats import lyrics_io

sys.modules[__name__] = lyrics_io
