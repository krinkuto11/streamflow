"""Profile-local opt-in. Reading an older profile must not rewrite its settings."""

RELIABILITY_DEFAULTS = {
    'reliability_enabled': False,
    'reliability_weight': 0.10,
    'reliability_min_checks': 5,
}


def reliability_options(checking, *, strict=False):
    """Return a detached view, disabling the rule on any malformed stored value."""
    options = dict(RELIABILITY_DEFAULTS)
    if isinstance(checking, dict):
        options.update({key: checking[key] for key in options if key in checking})
    weight, minimum = options['reliability_weight'], options['reliability_min_checks']
    if type(options['reliability_enabled']) is not bool:
        message = 'reliability_enabled must be a boolean'
    elif type(weight) not in (int, float) or not 0 <= weight <= 0.25:
        message = 'reliability_weight must be a number from 0 to 0.25'
    elif type(minimum) is not int or not 5 <= minimum <= 30:
        message = 'reliability_min_checks must be a whole number from 5 to 30'
    else:
        return options
    if strict:
        raise ValueError(message)
    return dict(RELIABILITY_DEFAULTS)
