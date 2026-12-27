"""Duration-weighted key estimation shared by score audit and arrangement."""
from collections import Counter

DIATONIC_SCALES = tuple(
    (root, frozenset((root + degree) % 12 for degree in (0, 2, 4, 5, 7, 9, 11)))
    for root in range(12)
)


def estimated_key(notes):
    weights = Counter()
    for n in notes:
        weights[round(n.pitch) % 12] += max(0, n.end_sec - n.start_sec)
    if not weights.total():
        return dict(tonic=None, mode=None, scale_pcs=[], confidence=0)
    # Relative major/minor share the same scale. Break ties by tonic and dominant duration.
    coverage, _, root, mode, scale = max(
        (sum(weights[pc] for pc in pcs), weights[r] + .5 * weights[(r + 7) % 12], r, mode, pcs)
        for major, pcs in DIATONIC_SCALES for r, mode in ((major, 'major'), ((major + 9) % 12, 'minor')))
    return dict(tonic='C C# D D# E F F# G G# A A# B'.split()[root], mode=mode, scale_pcs=sorted(scale),
                confidence=round(coverage / weights.total() * min(1, len(weights) / 7), 3))
