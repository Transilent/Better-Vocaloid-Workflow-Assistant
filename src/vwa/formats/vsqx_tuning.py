"""Compatibility name for the native VSQX adapter."""
import sys
from vwa.formats import vsqx_adapter

sys.modules[__name__] = vsqx_adapter
