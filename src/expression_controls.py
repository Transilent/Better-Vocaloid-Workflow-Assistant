"""Control steps used by the legacy calibration and adaptation features."""
from tuning_expression_helpers import (
    CONTROL_SPECS, STYLE_CONTROL_NAMES, TIMBRE_CONTROL_NAMES, ExpressionControl,
    control_labels, control_limits, neutral_values,
)


def calibration_controls():
    """Return the existing calibration tuple shape, including signed probes."""
    return {name: (spec.minimum, spec.maximum, spec.neutral, spec.calibration_step)
            for name, spec in CONTROL_SPECS.items()}


def adaptation_controls():
    """Return the conservative adaptation profile for supported style channels."""
    return {name: {'low': spec.minimum, 'high': spec.maximum,
                   'neutral': spec.neutral, 'step': spec.adaptation_step}
            for name, spec in CONTROL_SPECS.items() if spec.adaptation_step is not None}
