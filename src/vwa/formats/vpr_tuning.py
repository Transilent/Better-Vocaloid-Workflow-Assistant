"""Compatibility name for the native VPR adapter."""
import sys
from vwa.formats import vpr_adapter

sys.modules[__name__] = vpr_adapter
