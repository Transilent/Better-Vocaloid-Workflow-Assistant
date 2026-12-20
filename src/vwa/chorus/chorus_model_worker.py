"""Compatibility alias for callers that patch the former worker module."""
import sys

from vwa.app import model_batch

sys.modules[__name__] = model_batch
