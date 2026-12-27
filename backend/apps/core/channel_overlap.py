"""One contract for stored preferences, Full Check checkpoints and live batches."""

DEFAULT_OVERLAP_LIMIT = 2


def valid_overlap_limit(value):
    """JSON booleans, decimal numbers and strings are not channel counts."""
    return type(value) is int and 2 <= value <= 4


def effective_overlap_limit(enabled, value=None):
    """Old enabled configurations have the original two-channel ceiling."""
    if enabled is not True:
        return 1
    return value if valid_overlap_limit(value) else DEFAULT_OVERLAP_LIMIT
