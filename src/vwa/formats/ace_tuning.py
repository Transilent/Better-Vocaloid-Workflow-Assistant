"""Compatibility name for the native ACE adapter."""
import sys
from vwa.formats import acep_adapter

sys.modules[__name__] = acep_adapter
